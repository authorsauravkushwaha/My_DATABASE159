from datetime import timedelta

import pytest
from sqlalchemy import func, select
from test_api import auth, create_project, register
from test_api_keys import key_headers, make_key

from app import otp_delivery
from app.application_auth import now_utc, otp_digest
from app.models import AppUser, Collection, OtpChallenge, Record
from app.security import verify_password

PASSWORD = "a-unique-application-password!"


@pytest.fixture()
def app_workspace(client, monkeypatch):
    token, org = register(client)
    project = create_project(client, token, org)
    headers = auth(token)
    for name in ("notes", "private_admin"):
        assert (
            client.post(
                f"/v1/projects/{project}/collections",
                headers=headers,
                json={
                    "name": name,
                    "schema": {
                        "properties": {"title": {"type": "string"}},
                        "required": ["title"],
                        "indexes": ["title"],
                    },
                },
            ).status_code
            == 201
        )
    response = client.patch(
        f"/v1/projects/{project}/app-auth", headers=headers, json={"enabled": True, "enabled_collections": ["notes"]}
    )
    assert response.status_code == 200, response.text
    mailbox = []
    monkeypatch.setattr(otp_delivery, "ensure_delivery", lambda: None)
    monkeypatch.setattr(
        otp_delivery,
        "send_otp",
        lambda email, code, cid, purpose, pid: mailbox.append(
            {
                "email": email,
                "code": code,
                "challenge_id": cid,
                "purpose": purpose,
                "project_id": pid,
            }
        ),
    )
    return project, headers, f"/v1/app/{project}", mailbox


def signup(client, base, mailbox, email="customer@example.com"):
    response = client.post(base + "/auth/signup", json={"email": email})
    assert response.status_code == 202, response.text
    receipt = response.json()
    assert "code" not in receipt
    code = next(message["code"] for message in mailbox if message["challenge_id"] == receipt["challenge_id"])
    response = client.post(
        base + "/auth/otp/verify",
        json={**receipt_input(receipt, code), "password": PASSWORD, "profile": {"name": "Customer"}},
    )
    assert response.status_code == 200, response.text
    return response.json()


def receipt_input(receipt, code):
    return {"challenge_id": receipt["challenge_id"], "code": code}


def relax_cooldown(client, user_id):
    with client.testing_session() as session:
        user = session.get(AppUser, user_id)
        user.last_otp_at = now_utc() - timedelta(minutes=2)
        session.commit()


def test_signup_verification_and_secrets_are_not_returned_or_stored_plaintext(client, app_workspace):
    project, headers, base, mailbox = app_workspace
    customer = signup(client, base, mailbox, "Customer@Example.com")
    user = customer["user"]
    assert user["email"] == "customer@example.com" and user["email_verified_at"]
    assert user["profile"] == {"name": "Customer"}
    assert "password_hash" not in user and "code_digest" not in user
    with client.testing_session() as session:
        stored = session.get(AppUser, user["id"])
        challenge = session.get(OtpChallenge, mailbox[0]["challenge_id"])
        assert verify_password(PASSWORD, stored.password_hash) and stored.password_hash != PASSWORD
        assert challenge.code_digest == otp_digest(challenge.id, mailbox[0]["code"])
        assert challenge.code_digest != mailbox[0]["code"] and challenge.consumed_at
    assert (
        client.post(
            base + "/auth/otp/verify",
            json={"challenge_id": mailbox[0]["challenge_id"], "code": mailbox[0]["code"], "password": PASSWORD},
        ).status_code
        == 400
    )
    me = client.get(base + "/me", headers=auth(customer["access_token"]))
    assert me.status_code == 200 and me.json()["id"] == user["id"]
    assert client.get(f"/v1/projects/{project}", headers=auth(customer["access_token"])).status_code == 401
    assert client.get(base + "/me", headers=headers).status_code == 401
    assert client.get(base + "/me", headers=key_headers(make_key(client, project, headers))).status_code == 401
    listed = client.get(f"/v1/projects/{project}/app-users", headers=headers)
    assert listed.status_code == 200 and listed.json()["users"][0]["id"] == user["id"]
    assert PASSWORD not in listed.text and "digest" not in listed.text and "password_hash" not in listed.text


def test_login_requires_password_and_otp_then_logout_invalidates_all(client, app_workspace):
    _, _, base, mailbox = app_workspace
    customer = signup(client, base, mailbox)
    relax_cooldown(client, customer["user"]["id"])
    assert (
        client.post(base + "/auth/login", json={"email": "customer@example.com", "password": "wrong"}).status_code
        == 401
    )
    response = client.post(base + "/auth/login", json={"email": "customer@example.com", "password": PASSWORD})
    assert response.status_code == 202 and "access_token" not in response.json()
    receipt = response.json()
    verified = client.post(base + "/auth/otp/verify", json=receipt_input(receipt, mailbox[-1]["code"]))
    assert verified.status_code == 200
    second = verified.json()["access_token"]
    assert client.post(base + "/auth/logout", headers=auth(second)).status_code == 204
    for token in (second, customer["access_token"]):
        assert client.get(base + "/me", headers=auth(token)).status_code == 401


def test_otp_attempt_expiry_resend_and_send_budget(client, app_workspace):
    _, _, base, mailbox = app_workspace
    response = client.post(base + "/auth/signup", json={"email": "pending@example.com"})
    receipt = response.json()
    message = mailbox[-1]
    wrong = "000000" if message["code"] != "000000" else "999999"
    for _ in range(5):
        assert (
            client.post(
                base + "/auth/otp/verify", json={**receipt_input(receipt, wrong), "password": PASSWORD}
            ).status_code
            == 400
        )
    assert (
        client.post(
            base + "/auth/otp/verify", json={**receipt_input(receipt, message["code"]), "password": PASSWORD}
        ).status_code
        == 400
    )
    with client.testing_session() as session:
        challenge = session.get(OtpChallenge, message["challenge_id"])
        assert challenge.attempts == 5
        uid = challenge.app_user_id
    assert client.post(base + "/auth/signup", json={"email": "pending@example.com"}).status_code == 429
    relax_cooldown(client, uid)
    replacement = client.post(base + "/auth/otp/request", json={"email": "pending@example.com", "purpose": "signup"})
    assert replacement.status_code == 202 and replacement.json()["challenge_id"] != receipt["challenge_id"]
    assert (
        client.post(
            base + "/auth/otp/verify", json={**receipt_input(receipt, message["code"]), "password": PASSWORD}
        ).status_code
        == 400
    )
    with client.testing_session() as session:
        challenge = session.get(OtpChallenge, replacement.json()["challenge_id"])
        challenge.expires_at = now_utc() - timedelta(seconds=1)
        session.commit()
    assert (
        client.post(
            base + "/auth/otp/verify",
            json={**receipt_input(replacement.json(), mailbox[-1]["code"]), "password": PASSWORD},
        ).status_code
        == 400
    )
    relax_cooldown(client, uid)
    with client.testing_session() as session:
        session.get(AppUser, uid).otp_sent_count = 5
        session.commit()
    assert client.post(base + "/auth/signup", json={"email": "pending@example.com"}).status_code == 429


def test_password_reset_revokes_sessions_and_pending_login_codes(client, app_workspace):
    _, _, base, mailbox = app_workspace
    customer = signup(client, base, mailbox)
    uid = customer["user"]["id"]
    relax_cooldown(client, uid)
    login_receipt = client.post(
        base + "/auth/login", json={"email": "customer@example.com", "password": PASSWORD}
    ).json()
    login_code = mailbox[-1]["code"]
    relax_cooldown(client, uid)
    reset = client.post(base + "/auth/otp/request", json={"email": "customer@example.com", "purpose": "password_reset"})
    assert reset.status_code == 202
    code = mailbox[-1]["code"]
    new_password = "new-application-password-123!"
    verified = client.post(
        base + "/auth/otp/verify", json={**receipt_input(reset.json(), code), "password": new_password}
    )
    assert verified.status_code == 200
    assert client.get(base + "/me", headers=auth(customer["access_token"])).status_code == 401
    assert client.post(base + "/auth/otp/verify", json=receipt_input(login_receipt, login_code)).status_code == 400
    with client.testing_session() as session:
        assert verify_password(new_password, session.get(AppUser, uid).password_hash)
    unknown = client.post(
        base + "/auth/otp/request", json={"email": "missing@example.com", "purpose": "password_reset"}
    )
    assert unknown.status_code == 202 and set(unknown.json()) == set(reset.json())


def test_dataset_ownership_opt_in_pagination_and_admin_visibility(client, app_workspace):
    project, headers, base, mailbox = app_workspace
    one = signup(client, base, mailbox, "one-app@example.com")
    two = signup(client, base, mailbox, "two-app@example.com")
    a, b = auth(one["access_token"]), auth(two["access_token"])
    admin_record = client.post(
        f"/v1/projects/{project}/data/notes", headers=headers, json={"data": {"title": "admin"}}
    ).json()
    rows = []
    for n in range(3):
        created = client.post(
            base + "/data/notes",
            headers=a,
            json={"data": {"title": "owned " + str(n)}, "app_user_id": two["user"]["id"]},
        )
        assert created.status_code == 201, created.text
        rows.append(created.json())
        assert rows[-1]["app_user_id"] == one["user"]["id"]
    assert client.get(base + "/data/notes", headers=b).json()["records"] == []
    first = client.get(base + "/data/notes?limit=2", headers=a).json()
    assert len(first["records"]) == 2 and first["next_cursor"]
    second = client.get(base + "/data/notes?after=" + first["next_cursor"], headers=a).json()
    assert len(second["records"]) == 1 and second["next_cursor"] is None
    for record in (rows[0], admin_record):
        assert (
            client.patch(
                base + "/data/notes/" + record["id"], headers=b, json={"data": {"title": "stolen"}}
            ).status_code
            == 404
        )
        assert client.delete(base + "/data/notes/" + record["id"], headers=b).status_code == 404
        assert client.get(base + "/data/notes?after=" + record["id"], headers=b).status_code == 422
    assert client.get(base + "/data/private_admin", headers=a).status_code == 404
    assert client.post(base + "/data/private_admin", headers=a, json={"data": {"title": "no"}}).status_code == 404
    assert client.post(base + "/data/notes", headers=a, json={"data": {"title": 5}}).status_code == 422
    assert (
        client.patch(base + "/data/notes/" + rows[0]["id"], headers=a, json={"data": {"title": "updated"}}).status_code
        == 200
    )
    assert client.delete(base + "/data/notes/" + rows[0]["id"], headers=a).status_code == 204
    query = client.post(
        f"/v1/projects/{project}/data/notes/query",
        headers=headers,
        json={"filters": [{"field": "title", "value": "owned 1"}]},
    ).json()
    assert query["records"][0]["app_user_id"] == one["user"]["id"]
    assert client.get(f"/v1/projects/{project}/app-auth", headers=headers).json()["owned_records"] == 2


def test_disable_and_tenant_scope_are_enforced_everywhere(client, app_workspace):
    project, headers, base, mailbox = app_workspace
    customer = signup(client, base, mailbox)
    token = auth(customer["access_token"])
    _, org = register(client, "outsider@example.com")
    outsider_token = client.post(
        "/v1/auth/login", json={"email": "outsider@example.com", "password": "correct-horse-battery-7!"}
    ).json()["access_token"]
    other_project = create_project(client, outsider_token, org)
    other_base = f"/v1/app/{other_project}"
    assert (
        client.patch(
            f"/v1/projects/{other_project}/app-auth",
            headers=auth(outsider_token),
            json={"enabled": True, "enabled_collections": []},
        ).status_code
        == 200
    )
    assert client.get(other_base + "/me", headers=token).status_code == 401
    assert client.get(f"/v1/projects/{project}/app-users", headers=auth(outsider_token)).status_code == 404
    key = key_headers(make_key(client, project, headers, role="writer"))
    assert client.get(f"/v1/projects/{project}/app-auth", headers=key).status_code == 403
    uid = customer["user"]["id"]
    for state in (True, False):
        assert (
            client.patch(
                f"/v1/projects/{project}/app-users/{uid}", headers=headers, json={"disabled": state}
            ).status_code
            == 200
        )
        assert client.get(base + "/me", headers=token).status_code == 401
    assert (
        client.patch(
            f"/v1/projects/{project}/app-auth",
            headers=headers,
            json={"enabled": False, "enabled_collections": ["notes"]},
        ).status_code
        == 200
    )
    assert client.post(base + "/auth/signup", json={"email": "another@example.com"}).status_code == 404


def test_delivery_failure_rolls_back_and_login_lockout_persists(client, app_workspace, monkeypatch):
    _, _, base, mailbox = app_workspace
    customer = signup(client, base, mailbox)
    for _ in range(5):
        assert (
            client.post(base + "/auth/login", json={"email": "customer@example.com", "password": "wrong"}).status_code
            == 401
        )
    relax_cooldown(client, customer["user"]["id"])
    assert (
        client.post(base + "/auth/login", json={"email": "customer@example.com", "password": PASSWORD}).status_code
        == 401
    )
    with client.testing_session() as session:
        stored = session.get(AppUser, customer["user"]["id"])
        assert stored.password_failures == 5 and stored.password_locked_until
    from fastapi import HTTPException

    def fail(*args):
        raise HTTPException(503, "Delivery failed")

    monkeypatch.setattr(otp_delivery, "send_otp", fail)
    assert client.post(base + "/auth/signup", json={"email": "failure@example.com"}).status_code == 503
    with client.testing_session() as session:
        assert session.scalar(select(AppUser).where(AppUser.email == "failure@example.com")) is None


def test_pending_account_sets_password_only_at_verification_and_profile_is_bounded(client, app_workspace):
    _, _, base, mailbox = app_workspace
    receipt = client.post(base + "/auth/signup", json={"email": "pending@example.com"}).json()
    with client.testing_session() as session:
        stored = session.scalar(select(AppUser).where(AppUser.email == "pending@example.com"))
        assert stored.password_hash is None
    code = mailbox[-1]["code"]
    assert client.post(base + "/auth/otp/verify", json=receipt_input(receipt, code)).status_code == 422
    assert (
        client.post(base + "/auth/otp/verify", json={**receipt_input(receipt, code), "password": "short"}).status_code
        == 422
    )
    verified = client.post(
        base + "/auth/otp/verify", json={**receipt_input(receipt, code), "password": PASSWORD}
    ).json()
    headers = auth(verified["access_token"])
    assert client.patch(base + "/me", headers=headers, json={"profile": {"bio": "x" * 17_000}}).status_code == 422
    profile = client.patch(base + "/me", headers=headers, json={"profile": {"name": "New name"}})
    assert profile.status_code == 200 and profile.json()["profile"] == {"name": "New name"}


def test_project_delete_cascades_identity_and_owned_data(client, app_workspace):
    project, headers, base, mailbox = app_workspace
    customer = signup(client, base, mailbox)
    assert (
        client.post(
            base + "/data/notes", headers=auth(customer["access_token"]), json={"data": {"title": "cascade"}}
        ).status_code
        == 201
    )
    assert client.delete(f"/v1/projects/{project}", headers=headers).status_code == 204
    with client.testing_session() as session:
        for table in (AppUser, OtpChallenge, Record, Collection):
            assert session.scalar(select(func.count()).select_from(table)) == 0


def test_concurrent_otp_consumption_allows_one_success(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db import Base, get_session
    from app.main import app

    engine = create_engine(
        f"sqlite:///{tmp_path / 'concurrent.db'}", connect_args={"check_same_thread": False, "timeout": 15}
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    def override():
        with factory() as session:
            yield session

    mailbox = []
    monkeypatch.setattr(otp_delivery, "ensure_delivery", lambda: None)
    monkeypatch.setattr(otp_delivery, "send_otp", lambda email, code, cid, purpose, pid: mailbox.append((code, cid)))
    app.dependency_overrides[get_session] = override
    try:
        with TestClient(app) as concurrent_client:
            token, org = register(concurrent_client)
            project = create_project(concurrent_client, token, org)
            assert (
                concurrent_client.patch(
                    f"/v1/projects/{project}/app-auth",
                    headers=auth(token),
                    json={"enabled": True, "enabled_collections": []},
                ).status_code
                == 200
            )
            base = f"/v1/app/{project}"
            assert (
                concurrent_client.post(base + "/auth/signup", json={"email": "concurrent@example.com"}).status_code
                == 202
            )
            code, cid = mailbox[-1]
            barrier = Barrier(2)

            def verify():
                barrier.wait()
                return concurrent_client.post(
                    base + "/auth/otp/verify", json={"challenge_id": cid, "code": code, "password": PASSWORD}
                ).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: verify(), range(2)))
            assert sorted(results) == [200, 400]
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_application_auth_uses_strict_auth_rate_limit():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.middleware import RateLimitMiddleware

    limited = FastAPI()
    limited.add_middleware(RateLimitMiddleware, auth_limit=1, auth_window=60, limit=100, window=60, disabled=False)

    @limited.post("/v1/app/project/auth/signup")
    def signup_route():
        return {"ok": True}

    with TestClient(limited) as limited_client:
        assert limited_client.post("/v1/app/project/auth/signup").status_code == 200
        blocked = limited_client.post("/v1/app/project/auth/signup")
        assert blocked.status_code == 429 and blocked.headers["x-ratelimit-limit"] == "1"


def test_application_validation_errors_do_not_echo_credentials(client, app_workspace):
    _, _, base, _ = app_workspace
    response = client.post(base + "/auth/otp/verify", json={
        "challenge_id": "x" * 36, "code": "SENSITIVE-CODE", "password": "SHORT-SECRET",
    })
    assert response.status_code == 422
    assert "SENSITIVE-CODE" not in response.text and "SHORT-SECRET" not in response.text
    assert "input" not in response.text


def test_database_rejects_cross_project_record_ownership(client, app_workspace):
    from sqlalchemy.exc import IntegrityError

    _, headers, base, mailbox = app_workspace
    customer = signup(client, base, mailbox)
    _, org = register(client, "another-admin@example.com")
    # The same administrator can own a second project in its own organization.
    login = client.post("/v1/auth/login", json={"email": "another-admin@example.com", "password": "correct-horse-battery-7!"}).json()
    other_project = create_project(client, login["access_token"], org)
    collection = client.post(f"/v1/projects/{other_project}/collections", headers=auth(login["access_token"]), json={"name": "notes", "schema": {}}).json()
    with client.testing_session() as session:
        session.add(Record(project_id=other_project, collection_id=collection["id"], app_user_id=customer["user"]["id"], data={}))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
