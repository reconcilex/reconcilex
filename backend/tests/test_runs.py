"""API coverage for reconciliation run setup."""

from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import RunSource


def _register(client: TestClient, email: str, workspace_name: str) -> dict:
    response = client.post("/api/v1/auth/register", json={
        "email": email, "display_name": email.split("@")[0],
        "password": "correct-horse-battery-staple", "workspace_name": workspace_name,
    })
    assert response.status_code == 201, response.text
    return response.json()


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_analyst_can_create_run_with_snapshot_and_ordered_sources(client, database_session) -> None:
    admin = _register(client, "run-admin@example.test", "Finance")
    analyst = _register(client, "run-analyst@example.test", "Personal")
    admin_headers = _headers(admin["access_token"])
    workspace = client.get("/api/v1/workspaces", headers=admin_headers).json()[0]
    client.post(f"/api/v1/workspaces/{workspace['id']}/members", headers=admin_headers,
                json={"email": "run-analyst@example.test", "role": "analyst"})
    providers = []
    for name in ("Bank", "Ledger"):
        response = client.post(f"/api/v1/workspaces/{workspace['id']}/providers", headers=admin_headers,
                               json={"name": name, "provider_type": "mock_bank"})
        assert response.status_code == 201
        providers.append(response.json())

    created = client.post(f"/api/v1/workspaces/{workspace['id']}/runs",
                          headers=_headers(analyst["access_token"]), json={
        "name": " January close ",
        "provider_ids": [providers[0]["id"], providers[1]["id"]],
        "start_date": "2025-01-01", "end_date": "2025-01-31",
        "matching_fields": ["reference", "description"],
        "date_tolerance_days": 2, "amount_tolerance": "0.25",
    })

    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "January close"
    assert body["status"] == "pending"
    assert body["rules_snapshot"] == {
        "currency_matching": True, "amount_matching": True, "amount_tolerance": "0.25",
        "date_matching": True, "date_tolerance_days": 2,
        "matching_fields": ["reference", "description"],
    }
    sources = database_session.scalars(select(RunSource).where(
        RunSource.reconciliation_run_id == UUID(body["id"])
    ).order_by(RunSource.source_position)).all()
    assert [(source.provider_connection_id, source.source_position) for source in sources] == [
        (UUID(providers[0]["id"]), "A"),
        (UUID(providers[1]["id"]), "B"),
    ]


def test_run_rejects_duplicate_providers_and_reversed_dates(client) -> None:
    registration = _register(client, "run-validation@example.test", "Finance")
    headers = _headers(registration["access_token"])
    workspace = client.get("/api/v1/workspaces", headers=headers).json()[0]
    provider = client.post(f"/api/v1/workspaces/{workspace['id']}/providers", headers=headers,
                           json={"name": "Bank", "provider_type": "mock_bank"}).json()
    base = {"name": "Invalid", "provider_ids": [provider["id"], provider["id"]],
            "start_date": "2025-02-01", "end_date": "2025-01-01"}

    response = client.post(f"/api/v1/workspaces/{workspace['id']}/runs", headers=headers, json=base)

    assert response.status_code == 422


def test_run_rejects_provider_outside_workspace(client, database_session) -> None:
    first = _register(client, "run-first@example.test", "First")
    second = _register(client, "run-second@example.test", "Second")
    first_headers = _headers(first["access_token"])
    second_headers = _headers(second["access_token"])
    first_workspace = client.get("/api/v1/workspaces", headers=first_headers).json()[0]
    second_workspace = client.get("/api/v1/workspaces", headers=second_headers).json()[0]
    first_provider = client.post(f"/api/v1/workspaces/{first_workspace['id']}/providers", headers=first_headers,
                                 json={"name": "First bank", "provider_type": "mock_bank"}).json()
    second_provider = client.post(f"/api/v1/workspaces/{second_workspace['id']}/providers", headers=second_headers,
                                  json={"name": "Second bank", "provider_type": "mock_bank"}).json()

    response = client.post(f"/api/v1/workspaces/{first_workspace['id']}/runs", headers=first_headers, json={
        "name": "Cross workspace", "provider_ids": [first_provider["id"], second_provider["id"]],
        "start_date": "2025-01-01", "end_date": "2025-01-31",
    })

    assert response.status_code == 422
