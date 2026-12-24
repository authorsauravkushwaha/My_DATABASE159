"""Project application users, email OTPs, and owner-scoped datasets.

App JWTs are a separate credential class and cannot administer the workspace.
Database row locks serialize per-account OTP issue/consume and password counters.
"""

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import otp_delivery
from app.app_auth_schemas import (
    AppAuthSettings,
    AppAuthSettingsUpdate,
    AppLogin,
    AppSession,
    AppUserPage,
    AppUserResponse,
    AppUserStateUpdate,
    EmailInput,
    OtpReceipt,
    OtpRequest,
    OtpVerify,
    OwnedRecordPage,
    ProfileInput,
)
from app.db import get_session
from app.models import AppUser, Collection, OtpChallenge, Project, Record, new_id
from app.query_engine import sync_record_indexes
from app.schemas import RecordCreate, RecordResponse, RecordUpdate
from app.security import (
    ALGORITHM,
    TOKEN_TTL_SECONDS,
    Principal,
    _as_utc,
    _jwt_secret,
    bearer_scheme,
    get_current_user,
    hash_password,
    verify_password,
)

router = APIRouter()
OTP_TTL = 600
OTP_ATTEMPTS = 5
DUMMY_PASSWORD = hash_password(secrets.token_urlsafe(24))


def now_utc():
    return datetime.now(timezone.utc)


def otp_digest(challenge_id: str, code: str) -> str:
    # Unlike a plain hash of six digits, a keyed digest resists offline guessing
    # after a database-only leak. Changing the secret invalidates pending codes.
    secret = os.getenv("OTP_SECRET") or _jwt_secret()
    if len(secret) < 32:
        raise HTTPException(503, "OTP secret must be at least 32 characters")
    return hmac.new(secret.encode(), f"app-otp-v1:{challenge_id}:{code}".encode(), hashlib.sha256).hexdigest()


def app_project(project_id: str, session: Session) -> Project:
    project = session.get(Project, project_id)
    if project is None or not project.api_enabled or not project.app_auth_enabled:
        raise HTTPException(404, "Application authentication is unavailable")
    return project


def lock_account(session: Session, user_id: str) -> AppUser:
    # A no-op UPDATE obtains a write lock on SQLite as well as PostgreSQL. A
    # SELECT FOR UPDATE alone is ignored by SQLite. Always refresh stale state.
    session.execute(update(AppUser).where(AppUser.id == user_id).values(session_version=AppUser.session_version))
    user = session.get(AppUser, user_id, populate_existing=True)
    if user is None:
        raise HTTPException(401, "Application account unavailable")
    return user


def find_account(session: Session, project_id: str, email: str):
    return session.scalar(
        select(AppUser).where(AppUser.project_id == project_id, AppUser.email == email.strip().lower())
    )


def issue_challenge(session: Session, user: AppUser, purpose: str) -> OtpReceipt:
    now = now_utc()
    if user.last_otp_at and (now - _as_utc(user.last_otp_at)).total_seconds() < 60:
        raise HTTPException(429, "Wait 60 seconds before requesting another code", headers={"Retry-After": "60"})
    if user.otp_window_at is None or now - _as_utc(user.otp_window_at) >= timedelta(hours=1):
        user.otp_window_at = now
        user.otp_sent_count = 0
    if user.otp_sent_count >= 5:
        raise HTTPException(429, "Hourly verification email limit reached", headers={"Retry-After": "3600"})
    old = session.scalar(
        select(OtpChallenge).where(OtpChallenge.app_user_id == user.id, OtpChallenge.purpose == purpose)
    )
    if old:
        session.delete(old)
        session.flush()
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = OtpChallenge(
        id=new_id(), app_user_id=user.id, purpose=purpose, code_digest="", expires_at=now + timedelta(seconds=OTP_TTL)
    )
    challenge.code_digest = otp_digest(challenge.id, code)
    user.last_otp_at = now
    user.otp_sent_count += 1
    session.add(challenge)
    session.flush()
    # Synchronous delivery is deliberate: failures roll back pending state and
    # quotas. A commit failure after delivery can still produce an unusable email.
    otp_delivery.send_otp(user.email, code, challenge.id, purpose, user.project_id)
    session.commit()
    return OtpReceipt(challenge_id=challenge.id)


def fake_receipt():
    return OtpReceipt(challenge_id=new_id())


@router.post("/v1/app/{project_id}/auth/signup", response_model=OtpReceipt, status_code=202, tags=["application-auth"])
def signup(project_id: str, body: EmailInput, session: Session = Depends(get_session)):
    app_project(project_id, session)
    otp_delivery.ensure_delivery()
    user = find_account(session, project_id, str(body.email))
    if user is None:
        user = AppUser(project_id=project_id, email=str(body.email).strip().lower(), profile={})
        session.add(user)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            return fake_receipt()
    user = lock_account(session, user.id)
    if user.email_verified_at or user.disabled_at:
        return fake_receipt()
    return issue_challenge(session, user, "signup")


@router.post(
    "/v1/app/{project_id}/auth/otp/request", response_model=OtpReceipt, status_code=202, tags=["application-auth"]
)
def request_otp(project_id: str, body: OtpRequest, session: Session = Depends(get_session)):
    if body.purpose == "signup":
        return signup(project_id, EmailInput(email=body.email), session)
    app_project(project_id, session)
    otp_delivery.ensure_delivery()
    user = find_account(session, project_id, str(body.email))
    if user is None:
        return fake_receipt()
    user = lock_account(session, user.id)
    if not user.email_verified_at or user.disabled_at:
        return fake_receipt()
    return issue_challenge(session, user, "password_reset")


@router.post("/v1/app/{project_id}/auth/login", response_model=OtpReceipt, status_code=202, tags=["application-auth"])
def app_login(project_id: str, body: AppLogin, session: Session = Depends(get_session)):
    app_project(project_id, session)
    otp_delivery.ensure_delivery()
    user = find_account(session, project_id, str(body.email))
    invalid = HTTPException(401, "Invalid application email or password")
    if user is None:
        verify_password(body.password, DUMMY_PASSWORD)
        raise invalid
    user = lock_account(session, user.id)
    now = now_utc()
    if user.password_locked_until and _as_utc(user.password_locked_until) > now:
        raise invalid
    if user.password_locked_until:
        user.password_failures = 0
        user.password_locked_until = None
    if (
        not verify_password(body.password, user.password_hash or DUMMY_PASSWORD)
        or not user.email_verified_at
        or user.disabled_at
    ):
        user.password_failures += 1
        if user.password_failures >= 5:
            user.password_locked_until = now + timedelta(minutes=15)
        session.commit()
        raise invalid
    user.password_failures = 0
    return issue_challenge(session, user, "login")


def app_session(user: AppUser) -> AppSession:
    now = now_utc()
    token = jwt.encode(
        {
            "sub": user.id,
            "aud": user.project_id,
            "type": "app_access",
            "ver": user.session_version,
            "iat": now,
            "exp": now + timedelta(seconds=TOKEN_TTL_SECONDS),
        },
        _jwt_secret(),
        algorithm=ALGORITHM,
    )
    return AppSession(access_token=token, user=AppUserResponse.model_validate(user))


@router.post("/v1/app/{project_id}/auth/otp/verify", response_model=AppSession, tags=["application-auth"])
def verify_otp(project_id: str, body: OtpVerify, session: Session = Depends(get_session)):
    app_project(project_id, session)
    invalid = HTTPException(400, "Invalid, expired, or already-used verification code")
    challenge = session.get(OtpChallenge, body.challenge_id)
    if challenge is None:
        raise invalid
    user = lock_account(session, challenge.app_user_id)
    session.expire_all()
    challenge = session.get(OtpChallenge, body.challenge_id)
    now = now_utc()
    if (
        challenge is None
        or user.project_id != project_id
        or user.disabled_at
        or challenge.consumed_at
        or _as_utc(challenge.expires_at) <= now
        or challenge.attempts >= OTP_ATTEMPTS
    ):
        raise invalid
    challenge.attempts += 1
    if not hmac.compare_digest(challenge.code_digest, otp_digest(challenge.id, body.code)):
        session.commit()  # Wrong guesses must persist, including the fifth one.
        raise invalid
    if challenge.purpose in {"signup", "password_reset"} and body.password is None:
        session.commit()
        raise HTTPException(422, "A new password of 12–128 characters is required")
    if challenge.purpose == "signup":
        if user.email_verified_at:
            raise invalid
        # Password/profile are chosen only after proving mailbox ownership,
        # preventing pre-registration account hijacking.
        user.email_verified_at = now
        user.profile = body.profile
    elif not user.email_verified_at:
        raise invalid
    if challenge.purpose in {"signup", "password_reset"}:
        user.password_hash = hash_password(body.password)
        user.session_version += 1
        user.password_failures = 0
        user.password_locked_until = None
        session.execute(update(OtpChallenge).where(OtpChallenge.app_user_id == user.id).values(consumed_at=now))
    challenge.consumed_at = now
    session.commit()
    return app_session(user)


def get_app_user(
    project_id: str,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: Session = Depends(get_session),
) -> AppUser:
    app_project(project_id, session)
    invalid = HTTPException(401, "Invalid or expired application session", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise invalid
    try:
        claims = jwt.decode(
            credentials.credentials,
            _jwt_secret(),
            algorithms=[ALGORITHM],
            audience=project_id,
            options={"require": ["sub", "aud", "type", "ver", "exp", "iat"]},
        )
    except (jwt.InvalidTokenError, RuntimeError):
        raise invalid
    if claims.get("type") != "app_access" or not isinstance(claims.get("sub"), str):
        raise invalid
    user = session.get(AppUser, claims["sub"])
    if (
        user is None
        or user.project_id != project_id
        or not user.email_verified_at
        or user.disabled_at
        or claims["ver"] != user.session_version
    ):
        raise invalid
    return user


@router.get("/v1/app/{project_id}/me", response_model=AppUserResponse, tags=["application-auth"])
def me(user: AppUser = Depends(get_app_user)):
    return user


@router.patch("/v1/app/{project_id}/me", response_model=AppUserResponse, tags=["application-auth"])
def update_profile(body: ProfileInput, user: AppUser = Depends(get_app_user), session: Session = Depends(get_session)):
    user.profile = body.profile
    session.commit()
    return user


@router.post("/v1/app/{project_id}/auth/logout", status_code=204, tags=["application-auth"])
def logout_all(user: AppUser = Depends(get_app_user), session: Session = Depends(get_session)):
    user = lock_account(session, user.id)
    user.session_version += 1
    session.execute(update(OtpChallenge).where(OtpChallenge.app_user_id == user.id).values(consumed_at=now_utc()))
    session.commit()
    return Response(status_code=204)


def owner_collection(project_id: str, name: str, session: Session):
    collection = session.scalar(
        select(Collection).where(
            Collection.project_id == project_id, Collection.name == name, Collection.app_users_enabled.is_(True)
        )
    )
    if collection is None:
        raise HTTPException(404, "User dataset unavailable")
    return collection


def owned_query(user: AppUser, collection: Collection):
    return select(Record).where(
        Record.project_id == user.project_id, Record.collection_id == collection.id, Record.app_user_id == user.id
    )


@router.get("/v1/app/{project_id}/data/{collection_name}", response_model=OwnedRecordPage, tags=["application-data"])
def list_owned(
    project_id: str,
    collection_name: str,
    limit: int = Query(50, ge=1, le=1000),
    after: str | None = Query(None, max_length=36),
    user: AppUser = Depends(get_app_user),
    session: Session = Depends(get_session),
):
    collection = owner_collection(project_id, collection_name, session)
    query = owned_query(user, collection)
    if after:
        anchor = session.scalar(query.where(Record.id == after))
        if anchor is None:
            raise HTTPException(422, "Invalid owner-scoped pagination cursor")
        query = query.where(tuple_(Record.created_at, Record.id) > (anchor.created_at, anchor.id))
    rows = list(session.scalars(query.order_by(Record.created_at, Record.id).limit(limit + 1)))
    return OwnedRecordPage(
        records=[RecordResponse.model_validate(row) for row in rows[:limit]],
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )


@router.post(
    "/v1/app/{project_id}/data/{collection_name}",
    response_model=RecordResponse,
    status_code=201,
    tags=["application-data"],
)
def create_owned(
    project_id: str,
    collection_name: str,
    body: RecordCreate,
    user: AppUser = Depends(get_app_user),
    session: Session = Depends(get_session),
):
    from app.main import validate_record

    collection = owner_collection(project_id, collection_name, session)
    validate_record(collection, body.data)
    record = Record(project_id=project_id, collection_id=collection.id, app_user_id=user.id, data=body.data)
    session.add(record)
    session.flush()
    sync_record_indexes(session, collection, record.id, body.data, False)
    session.commit()
    return record


@router.patch(
    "/v1/app/{project_id}/data/{collection_name}/{record_id}", response_model=RecordResponse, tags=["application-data"]
)
def update_owned(
    project_id: str,
    collection_name: str,
    record_id: str,
    body: RecordUpdate,
    user: AppUser = Depends(get_app_user),
    session: Session = Depends(get_session),
):
    from app.main import validate_record

    collection = owner_collection(project_id, collection_name, session)
    record = session.scalar(owned_query(user, collection).where(Record.id == record_id))
    if record is None:
        raise HTTPException(404, "Record not found")
    merged = {**record.data, **body.data}
    validate_record(collection, merged)
    record.data = merged
    sync_record_indexes(session, collection, record.id, merged, True)
    session.commit()
    return record


@router.delete("/v1/app/{project_id}/data/{collection_name}/{record_id}", status_code=204, tags=["application-data"])
def delete_owned(
    project_id: str,
    collection_name: str,
    record_id: str,
    user: AppUser = Depends(get_app_user),
    session: Session = Depends(get_session),
):
    collection = owner_collection(project_id, collection_name, session)
    record = session.scalar(owned_query(user, collection).where(Record.id == record_id))
    if record is None:
        raise HTTPException(404, "Record not found")
    session.delete(record)
    session.commit()
    return Response(status_code=204)


def admin_project(project_id: str, principal: Principal, session: Session):
    from app.main import get_authorized_project, require_project_admin

    project = get_authorized_project(project_id, principal, session)
    require_project_admin(project, principal, session)
    return project


@router.get("/v1/projects/{project_id}/app-auth", response_model=AppAuthSettings, tags=["application-admin"])
def get_settings(
    project_id: str, principal: Principal = Depends(get_current_user), session: Session = Depends(get_session)
):
    project = admin_project(project_id, principal, session)
    total = session.scalar(select(func.count()).select_from(AppUser).where(AppUser.project_id == project_id))
    verified = session.scalar(
        select(func.count())
        .select_from(AppUser)
        .where(AppUser.project_id == project_id, AppUser.email_verified_at.is_not(None))
    )
    disabled = session.scalar(
        select(func.count())
        .select_from(AppUser)
        .where(AppUser.project_id == project_id, AppUser.disabled_at.is_not(None))
    )
    records = session.scalar(
        select(func.count()).select_from(Record).where(Record.project_id == project_id, Record.app_user_id.is_not(None))
    )
    collections = list(
        session.scalars(
            select(Collection.name)
            .where(Collection.project_id == project_id, Collection.app_users_enabled.is_(True))
            .order_by(Collection.name)
        )
    )
    return AppAuthSettings(
        enabled=project.app_auth_enabled,
        enabled_collections=collections,
        total_users=total,
        verified_users=verified,
        disabled_users=disabled,
        owned_records=records,
        delivery=otp_delivery.delivery_mode(),
    )


@router.patch("/v1/projects/{project_id}/app-auth", response_model=AppAuthSettings, tags=["application-admin"])
def set_settings(
    project_id: str,
    body: AppAuthSettingsUpdate,
    principal: Principal = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    project = admin_project(project_id, principal, session)
    collections = list(session.scalars(select(Collection).where(Collection.project_id == project_id)))
    if set(body.enabled_collections) - {collection.name for collection in collections}:
        raise HTTPException(422, "Unknown collection in application dataset settings")
    project.app_auth_enabled = body.enabled
    for collection in collections:
        collection.app_users_enabled = collection.name in body.enabled_collections
    session.commit()
    return get_settings(project_id, principal, session)


@router.get("/v1/projects/{project_id}/app-users", response_model=AppUserPage, tags=["application-admin"])
def list_app_users(
    project_id: str,
    limit: int = Query(50, ge=1, le=1000),
    after: str | None = Query(None, max_length=36),
    principal: Principal = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    admin_project(project_id, principal, session)
    query = select(AppUser).where(AppUser.project_id == project_id)
    if after:
        anchor = session.scalar(query.where(AppUser.id == after))
        if anchor is None:
            raise HTTPException(422, "Invalid application user cursor")
        query = query.where(tuple_(AppUser.created_at, AppUser.id) > (anchor.created_at, anchor.id))
    users = list(session.scalars(query.order_by(AppUser.created_at, AppUser.id).limit(limit + 1)))
    return AppUserPage(
        users=[AppUserResponse.model_validate(user) for user in users[:limit]],
        next_cursor=users[limit - 1].id if len(users) > limit else None,
    )


@router.patch(
    "/v1/projects/{project_id}/app-users/{user_id}", response_model=AppUserResponse, tags=["application-admin"]
)
def set_user_state(
    project_id: str,
    user_id: str,
    body: AppUserStateUpdate,
    principal: Principal = Depends(get_current_user),
    session: Session = Depends(get_session),
):
    admin_project(project_id, principal, session)
    user = session.scalar(select(AppUser).where(AppUser.project_id == project_id, AppUser.id == user_id))
    if user is None:
        raise HTTPException(404, "Application user not found")
    user = lock_account(session, user.id)
    user.disabled_at = now_utc() if body.disabled else None
    user.session_version += 1
    session.execute(update(OtpChallenge).where(OtpChallenge.app_user_id == user.id).values(consumed_at=now_utc()))
    session.commit()
    return user
