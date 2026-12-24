"""Authentication, workspace-isolation, and provider-config API coverage."""

from fastapi.testclient import TestClient

from app.provider_sync import DeterministicMockAdapter, MOCK_ADAPTERS


def register(client: TestClient, email: str, workspace_name: str) -> dict:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "display_name": email.split("@")[0],
            "password": "correct-horse-battery-staple",
            "workspace_name": workspace_name,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_administrator_can_manage_provider_without_exposing_credentials(client: TestClient) -> None:
    registration = register(client, "admin@example.test", "Finance")
    token = registration["access_token"]
    workspace = client.get("/api/v1/workspaces", headers=bearer(token)).json()[0]

    create_response = client.post(
        f"/api/v1/workspaces/{workspace['id']}/providers",
        headers=bearer(token),
        json={
            "name": "Demo Bank",
            "provider_type": "mock_bank",
            "configuration": {"region": "eu"},
            "credentials": {"api_key": "do-not-return-this"},
        },
    )

    assert create_response.status_code == 201, create_response.text
    created = create_response.json()
    assert created["name"] == "Demo Bank"
    assert "credentials" not in created

    list_response = client.get(
        f"/api/v1/workspaces/{workspace['id']}/providers",
        headers=bearer(token),
    )
    assert list_response.status_code == 200
    assert list_response.json() == [created]


def test_workspace_member_cannot_manage_provider_configuration(client: TestClient) -> None:
    admin = register(client, "admin@example.test", "Finance")
    analyst = register(client, "analyst@example.test", "Personal")
    admin_token = admin["access_token"]
    analyst_token = analyst["access_token"]
    workspace = client.get("/api/v1/workspaces", headers=bearer(admin_token)).json()[0]

    add_member_response = client.post(
        f"/api/v1/workspaces/{workspace['id']}/members",
        headers=bearer(admin_token),
        json={"email": "analyst@example.test", "role": "analyst"},
    )
    assert add_member_response.status_code == 201, add_member_response.text

    create_response = client.post(
        f"/api/v1/workspaces/{workspace['id']}/providers",
        headers=bearer(analyst_token),
        json={"name": "Unauthorized", "provider_type": "mock_bank"},
    )
    assert create_response.status_code == 403


def test_non_member_cannot_list_other_workspace_providers(client: TestClient) -> None:
    first_user = register(client, "first@example.test", "Finance")
    second_user = register(client, "second@example.test", "Other")
    first_token = first_user["access_token"]
    second_token = second_user["access_token"]
    workspace = client.get("/api/v1/workspaces", headers=bearer(first_token)).json()[0]

    response = client.get(
        f"/api/v1/workspaces/{workspace['id']}/providers",
        headers=bearer(second_token),
    )
    assert response.status_code == 403


def test_admin_can_sync_provider_and_members_can_read_latest_status(client: TestClient) -> None:
    admin = register(client, "sync-admin@example.test", "Finance")
    analyst = register(client, "sync-analyst@example.test", "Personal")
    headers = bearer(admin["access_token"])
    workspace = client.get("/api/v1/workspaces", headers=headers).json()[0]
    assert client.post(
        f"/api/v1/workspaces/{workspace['id']}/members",
        headers=headers,
        json={"email": "sync-analyst@example.test", "role": "analyst"},
    ).status_code == 201
    provider = client.post(
        f"/api/v1/workspaces/{workspace['id']}/providers",
        headers=headers,
        json={"name": "Demo Bank", "provider_type": "mock_bank"},
    ).json()

    sync = client.post(
        f"/api/v1/workspaces/{workspace['id']}/providers/{provider['id']}/syncs",
        headers=headers,
    )

    assert sync.status_code == 200, sync.text
    assert sync.json()["status"] == "succeeded"
    assert sync.json()["records_received"] == 6
    assert sync.json()["last_successful_sync_at"] is not None
    latest = client.get(
        f"/api/v1/workspaces/{workspace['id']}/providers/{provider['id']}/syncs/latest",
        headers=bearer(analyst["access_token"]),
    )
    assert latest.status_code == 200
    assert latest.json()["id"] == sync.json()["id"]
    denied = client.post(
        f"/api/v1/workspaces/{workspace['id']}/providers/{provider['id']}/syncs",
        headers=bearer(analyst["access_token"]),
    )
    assert denied.status_code == 403


def test_provider_polling_health_exposes_aggregate_worker_metrics(client: TestClient) -> None:
    response = client.get("/api/v1/health/providers")

    assert response.status_code == 200
    payload = response.json()
    assert payload["enabled"] is True
    assert payload["running"] is True
    assert payload["interval_seconds"] > 0
    assert payload["cycles_started"] == 0
    assert payload["provider_attempts"] == 0
    assert "provider_id" not in payload
    assert "credentials" not in payload


def test_sync_failure_is_visible_from_latest_status(client: TestClient) -> None:
    registration = register(client, "sync-failure@example.test", "Finance")
    headers = bearer(registration["access_token"])
    workspace = client.get("/api/v1/workspaces", headers=headers).json()[0]
    provider = client.post(
        f"/api/v1/workspaces/{workspace['id']}/providers",
        headers=headers,
        json={"name": "Unsupported", "provider_type": "unknown_provider"},
    ).json()

    response = client.post(
        f"/api/v1/workspaces/{workspace['id']}/providers/{provider['id']}/syncs",
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert response.json()["records_accepted"] == 0
    assert response.json()["error_message"] == "Provider synchronization failed. Check provider configuration and retry."
    latest = client.get(
        f"/api/v1/workspaces/{workspace['id']}/providers/{provider['id']}/syncs/latest",
        headers=headers,
    )
    assert latest.status_code == 200
    assert latest.json()["status"] == "failed"
    assert latest.json()["last_successful_sync_at"] is None


def test_failed_retry_keeps_last_successful_sync_time(client: TestClient, monkeypatch) -> None:
    registration = register(client, "sync-retry@example.test", "Finance")
    headers = bearer(registration["access_token"])
    workspace = client.get("/api/v1/workspaces", headers=headers).json()[0]
    provider = client.post(
        f"/api/v1/workspaces/{workspace['id']}/providers",
        headers=headers,
        json={"name": "Demo Bank", "provider_type": "mock_bank"},
    ).json()
    path = f"/api/v1/workspaces/{workspace['id']}/providers/{provider['id']}/syncs"
    first = client.post(path, headers=headers)
    assert first.json()["status"] == "succeeded"
    successful_at = first.json()["last_successful_sync_at"]
    monkeypatch.setitem(MOCK_ADAPTERS, "mock_bank", DeterministicMockAdapter([
        {"external_id": "invalid", "transaction_date": "bad-date", "amount": "1.00", "currency": "EUR"},
    ]))

    failed = client.post(path, headers=headers)

    assert failed.json()["status"] == "failed"
    latest = client.get(f"{path}/latest", headers=headers)
    assert latest.json()["status"] == "failed"
    assert latest.json()["last_successful_sync_at"] == successful_at
