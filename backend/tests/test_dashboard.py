"""Workspace dashboard summary coverage."""

from fastapi.testclient import TestClient


def register(client: TestClient, email: str, workspace: str) -> dict:
    response = client.post("/api/v1/auth/register", json={
        "email": email, "display_name": email.split("@")[0],
        "password": "correct-horse-battery-staple", "workspace_name": workspace,
    })
    assert response.status_code == 201
    return response.json()


def test_dashboard_reports_run_totals_and_provider_health(client: TestClient) -> None:
    account = register(client, "dashboard@example.test", "Finance")
    headers = {"Authorization": f"Bearer {account['access_token']}"}
    workspace = client.get("/api/v1/workspaces", headers=headers).json()[0]
    providers = []
    for name, kind in (("Bank", "mock_bank"), ("Ledger", "mock_ledger")):
        provider = client.post(f"/api/v1/workspaces/{workspace['id']}/providers", headers=headers, json={
            "name": name, "provider_type": kind,
        }).json()
        providers.append(provider)
    assert client.post(
        f"/api/v1/workspaces/{workspace['id']}/providers/{providers[0]['id']}/syncs", headers=headers,
    ).json()["status"] == "succeeded"
    run = client.post(f"/api/v1/workspaces/{workspace['id']}/runs", headers=headers, json={
        "name": "Dashboard run", "provider_ids": [providers[0]["id"], providers[1]["id"]],
        "start_date": "2025-01-01", "end_date": "2025-01-31",
    })
    assert run.status_code == 201

    response = client.get(f"/api/v1/workspaces/{workspace['id']}/dashboard", headers=headers)

    assert response.status_code == 200
    assert response.json()["total_runs"] == 1
    assert response.json()["pending_runs"] == 1
    assert response.json()["completed_runs"] == 0
    assert response.json()["provider_connections"] == 2
    assert response.json()["providers_with_successful_sync"] == 1
    health = {item["name"]: item for item in response.json()["provider_health"]}
    assert health["Bank"]["latest_sync_status"] == "succeeded"
    assert health["Bank"]["last_successful_sync_at"] is not None
    assert health["Ledger"]["latest_sync_status"] is None
    assert response.json()["recent_runs"][0]["id"] == run.json()["id"]


def test_dashboard_is_workspace_scoped(client: TestClient) -> None:
    first = register(client, "dashboard-first@example.test", "First")
    second = register(client, "dashboard-second@example.test", "Second")
    first_workspace = client.get("/api/v1/workspaces", headers={
        "Authorization": f"Bearer {first['access_token']}"
    }).json()[0]
    response = client.get(f"/api/v1/workspaces/{first_workspace['id']}/dashboard", headers={
        "Authorization": f"Bearer {second['access_token']}"
    })

    assert response.status_code == 403
