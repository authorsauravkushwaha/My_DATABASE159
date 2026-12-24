import pytest
from sqlalchemy import event
from test_api import auth, create_project, register
from test_api_keys import key_headers, make_key

from app import analytics

METRICS = [
    {"op": "count", "alias": "records"},
    {"op": "count", "field": "amount", "alias": "valued"},
    *[{"op": op, "field": "amount", "alias": op} for op in ("sum", "avg", "min", "max")],
]


@pytest.fixture()
def workspace(client):
    token, org = register(client)
    project = create_project(client, token, org)
    headers = auth(token)
    response = client.post(f"/v1/projects/{project}/collections", headers=headers, json={
        "name": "sales", "schema": {
            "properties": {"region": {"type": "string"}, "amount": {"type": "number"}, "active": {"type": "boolean"},
                           "label": {"type": "string"}, "tags": {"type": "array"}, "nothing": {"type": "null"}},
            "required": [], "indexes": ["region", "amount", "label"],
        },
    })
    assert response.status_code == 201, response.text
    base = f"/v1/projects/{project}/data/sales"
    response = client.post(base + "/batch", headers=headers, json={"records": [
        {"region": "east", "amount": 10, "active": True, "label": "purchase " * 50},
        {"region": "east", "amount": 30, "active": False},
        {"region": "west", "amount": -5, "active": True},
        {"region": "west", "active": True},
        {"active": False},
    ]})
    assert response.status_code == 201, response.text
    return project, headers, base, response.json()["ids"]


def test_grouped_and_ungrouped_metrics_with_missing_fields(client, workspace):
    _, headers, base, _ = workspace
    response = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rows"] == [{"group": {}, "values": {"records": 5, "valued": 3, "sum": 35, "avg": 35 / 3, "min": -5, "max": 30}}]
    assert body["matched"] == body["scanned"] == 5
    assert body["total_groups"] == body["returned"] == 1
    assert not body["truncated"] and body["elapsed_ms"] >= 0
    response = client.post(base + "/aggregate", headers=headers, json={
        "metrics": METRICS, "group_by": ["region"], "order_by": "sum", "sort_dir": "desc", "limit": 2,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_groups"] == 3 and body["truncated"] and body["returned"] == 2
    assert [row["group"]["region"] for row in body["rows"]] == ["east", None]
    assert body["rows"][0]["values"] == {"records": 2, "valued": 2, "sum": 40, "avg": 20, "min": 10, "max": 30}
    assert body["rows"][1]["values"] == {"records": 1, "valued": 0, "sum": 0, "avg": None, "min": None, "max": None}


def test_filters_share_indexes_and_apply_residuals(client, workspace):
    _, headers, base, _ = workspace
    response = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS, "filters": [
        {"field": "region", "value": "east"}, {"field": "active", "value": True},
    ]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["matched"] == 1 and body["scanned"] == 2
    assert body["index_used"] and body["indexed_fields_used"] == ["region"]
    assert body["rows"][0]["values"]["sum"] == 10


def test_empty_results_and_null_groups(client, workspace):
    _, headers, base, _ = workspace
    query = {"metrics": METRICS, "filters": [{"field": "region", "value": "missing"}]}
    body = client.post(base + "/aggregate", headers=headers, json=query).json()
    assert body["matched"] == 0 and body["scanned"] == 0
    assert body["rows"] == [{"group": {}, "values": {"records": 0, "valued": 0, "sum": 0, "avg": None, "min": None, "max": None}}]
    query["group_by"] = ["region"]
    body = client.post(base + "/aggregate", headers=headers, json=query).json()
    assert body["rows"] == [] and body["total_groups"] == 0
    body = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS, "group_by": ["nothing", "active"]}).json()
    assert body["total_groups"] == 2
    assert all(row["group"]["nothing"] is None for row in body["rows"])


@pytest.mark.parametrize("query", [
    {"metrics": []},
    {"metrics": [{"op": "median", "field": "amount", "alias": "x"}]},
    {"metrics": [{"op": "sum", "alias": "x"}]},
    {"metrics": [{"op": "sum", "field": "region", "alias": "x"}]},
    {"metrics": [{"op": "count", "field": "missing", "alias": "x"}]},
    {"metrics": [{"op": "count", "alias": "x"}] * 2},
    {"metrics": METRICS, "group_by": ["region", "region"]},
    {"metrics": METRICS, "group_by": ["missing"]},
    {"metrics": METRICS, "group_by": ["tags"]},
    {"metrics": METRICS, "order_by": "missing"},
    {"metrics": METRICS, "filters": [{"field": "missing", "value": 1}]},
    {"metrics": METRICS, "limit": 0},
    {"metrics": METRICS, "limit": 1001},
    {"metrics": METRICS, "after": "unsupported"},
])
def test_aggregate_request_validation(client, workspace, query):
    _, headers, base, _ = workspace
    response = client.post(base + "/aggregate", headers=headers, json=query)
    assert response.status_code == 422, response.text


def test_scan_group_and_key_budgets_are_explicit_errors(client, workspace, monkeypatch):
    _, headers, base, _ = workspace
    monkeypatch.setattr(analytics, "MAX_SCAN_PER_QUERY", 3)
    response = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS})
    assert response.status_code == 422 and "candidate records" in response.json()["detail"]
    for region, count in [("east", 2), ("west", 2)]:
        response = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS, "filters": [{"field": "region", "value": region}]})
        assert response.status_code == 200 and response.json()["matched"] == count
    # Exactly the limit must succeed, without an off-by-one rejection.
    response = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS, "filters": [{"field": "amount", "op": "gte", "value": -5}]})
    assert response.status_code == 200 and response.json()["matched"] == 3
    monkeypatch.setattr(analytics, "MAX_SCAN_PER_QUERY", 100)
    monkeypatch.setattr(analytics, "MAX_AGGREGATE_GROUPS", 2)
    response = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS, "group_by": ["region"]})
    assert response.status_code == 422 and "groups" in response.json()["detail"]
    monkeypatch.setattr(analytics, "MAX_AGGREGATE_GROUPS", 1000)
    monkeypatch.setattr(analytics, "MAX_GROUP_KEY_BYTES", 1)
    response = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS, "group_by": ["region"]})
    assert response.status_code == 422 and "memory budget" in response.json()["detail"]


def test_analytics_read_authorization_and_api_toggle(client, workspace):
    project, headers, base, _ = workspace
    reader = key_headers(make_key(client, project, headers, role="reader"))
    other_token, _ = register(client, "other@example.com")
    for endpoint, query in [("aggregate", {"metrics": METRICS}), ("explain", {})]:
        assert client.post(base + "/" + endpoint, headers=reader, json=query).status_code == 200
        assert client.post(base + "/" + endpoint, json=query).status_code == 401
        assert client.post(base + "/" + endpoint, headers=auth(other_token), json=query).status_code == 404
    response = client.patch(f"/v1/projects/{project}", headers=headers, json={"api_enabled": False})
    assert response.status_code == 200
    for endpoint, query in [("aggregate", {"metrics": METRICS}), ("explain", {})]:
        assert client.post(base + "/" + endpoint, headers=reader, json=query).status_code == 403


def test_explain_reports_logical_paths_without_reading_records(client, workspace):
    _, headers, base, ids = workspace
    statements = []
    with client.testing_session() as session:
        engine = session.get_bind()
    def capture(_conn, _cursor, statement, _params, _ctx, _many):
        statements.append(statement)
    event.listen(engine, "before_cursor_execute", capture)
    try:
        response = client.post(base + "/explain", headers=headers, json={"filters": [
            {"field": "region", "value": "east"}, {"field": "active", "value": True},
        ], "select": ["amount"], "sort_dir": "desc", "after": "not-resolved-in-explain"})
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["access_path"] == "secondary_index" and body["indexed_fields_used"] == ["region"]
    assert len(body["pushed_filters"]) == len(body["residual_filters"]) == 1
    assert body["projection"] == ["amount"] and body["cursor_requested"]
    assert body["order_by"] == ["created_at desc", "id desc"] and body["scan_limit"] == 100_000
    assert not any("FROM records" in statement or "FROM record_field_indexes" in statement for statement in statements)
    assert client.post(base + "/explain", headers=headers, json={}).json()["access_path"] == "collection_scan"
    body = client.post(base + "/explain", headers=headers, json={"filters": [{"field": "id", "value": ids[0]}]}).json()
    assert body["access_path"] == "primary_key_lookup" and body["residual_filters"] == []
    assert client.post(base + "/explain", headers=headers, json={"select": ["missing"]}).status_code == 422


def test_multiple_cursor_chunks_and_finite_results(client, workspace, monkeypatch):
    _, headers, base, _ = workspace
    monkeypatch.setattr(analytics, "STREAM_CHUNK_SIZE", 2)
    response = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS, "group_by": ["active"]})
    assert response.status_code == 200 and response.json()["matched"] == 5
    assert sum(row["values"]["records"] for row in response.json()["rows"]) == 5
    response = client.post(base + "/batch", headers=headers, json={"records": [{"amount": 1e308}, {"amount": 1e308}]})
    assert response.status_code == 201, response.text
    response = client.post(base + "/aggregate", headers=headers, json={"metrics": METRICS})
    assert response.status_code == 422 and "finite range" in response.json()["detail"]


def test_index_boundary_precision_does_not_change_query_or_aggregate_results(client, workspace):
    _, headers, base, _ = workspace
    boundary = 2 ** 53
    prefix = "x" * 512
    response = client.post(base + "/batch", headers=headers, json={"records": [
        {"amount": boundary, "label": prefix}, {"amount": boundary + 1, "label": prefix + "z"},
    ]})
    assert response.status_code == 201, response.text
    for filter_, expected in [
        ({"field": "amount", "op": "gt", "value": boundary}, 1),
        ({"field": "amount", "op": "eq", "value": boundary + 1}, 1),
        ({"field": "label", "op": "gt", "value": prefix}, 1),
    ]:
        query = client.post(base + "/query", headers=headers, json={"filters": [filter_]})
        summary = client.post(base + "/aggregate", headers=headers, json={"filters": [filter_], "metrics": METRICS})
        assert query.status_code == summary.status_code == 200
        assert query.json()["returned"] == summary.json()["matched"] == expected
