from test_api import auth, create_project, register

from app.models import AuditEvent


def test_security_mutations_are_audited_without_secrets_or_record_payloads(client):
    token, organization_id = register(client, "audit@example.com")
    project_id = create_project(client, token, organization_id, "audit-workspace")
    headers = auth(token)
    collection = client.post(
        f"/v1/projects/{project_id}/collections",
        headers=headers,
        json={"name": "events", "schema": {"properties": {"note": {"type": "string"}}}},
    )
    assert collection.status_code == 201
    key = client.post(
        f"/v1/projects/{project_id}/api-keys",
        headers=headers,
        json={"name": "automation", "role": "writer"},
    )
    assert key.status_code == 201
    secret = key.json()["api_key"]
    assert client.delete(
        f"/v1/projects/{project_id}/api-keys/{key.json()['id']}", headers=headers,
    ).status_code == 204

    response = client.get(f"/v1/organizations/{organization_id}/audit-events", headers=headers)
    assert response.status_code == 200
    events = response.json()["events"]
    actions = {event["event_type"] for event in events}
    assert {"project.created", "collection.created", "api_key.created", "api_key.revoked"} <= actions
    assert secret not in response.text
    assert all("data" not in event["details"] for event in events)

    # Events are durable rows in the same SQL database as the mutations.
    with client.testing_session() as session:
        assert session.query(AuditEvent).filter_by(organization_id=organization_id).count() >= 4


def test_audit_log_is_admin_only_and_tenant_scoped(client):
    owner, organization_id = register(client, "audit-owner@example.com")
    create_project(client, owner, organization_id, "audit-main")
    owner_headers = auth(owner)
    token, second_org = register(client, "audit-other@example.com")

    assert client.get(f"/v1/organizations/{organization_id}/audit-events", headers=auth(token)).status_code == 404
    assert client.get(f"/v1/organizations/{second_org}/audit-events", headers=auth(token)).status_code == 200
    response = client.get(
        f"/v1/organizations/{organization_id}/audit-events?limit=1",
        headers=owner_headers,
    )
    assert response.status_code == 200
    assert len(response.json()["events"]) == 1
