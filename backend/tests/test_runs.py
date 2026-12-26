"""API coverage for reconciliation run setup."""

import csv
import io
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import IssueStatus, MatchClassification, MatchResult, RunSource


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


def test_execute_run_persists_results_and_cannot_be_executed_twice(client) -> None:
    registration = _register(client, "execute-run@example.test", "Finance")
    headers = _headers(registration["access_token"])
    workspace = client.get("/api/v1/workspaces", headers=headers).json()[0]
    providers = []
    for name, provider_type in (("Bank", "mock_bank"), ("Ledger", "mock_ledger")):
        provider = client.post(f"/api/v1/workspaces/{workspace['id']}/providers", headers=headers, json={
            "name": name, "provider_type": provider_type,
        }).json()
        providers.append(provider)
        sync = client.post(
            f"/api/v1/workspaces/{workspace['id']}/providers/{provider['id']}/syncs",
            headers=headers,
        )
        assert sync.json()["status"] == "succeeded"
    created = client.post(f"/api/v1/workspaces/{workspace['id']}/runs", headers=headers, json={
        "name": "January reconciliation",
        "provider_ids": [providers[0]["id"], providers[1]["id"]],
        "start_date": "2025-01-15", "end_date": "2025-01-31",
    })
    assert created.status_code == 201, created.text
    run_id = created.json()["id"]
    run_path = f"/api/v1/workspaces/{workspace['id']}/runs/{run_id}"

    execution = client.post(f"/api/v1/workspaces/{workspace['id']}/runs/{run_id}/execute", headers=headers)

    assert execution.status_code == 200, execution.text
    assert execution.json()["status"] == "completed"
    assert execution.json()["classification_counts"] == {
        "matched": 1,
        "missing_from_source_b": 1,
        "missing_from_source_a": 1,
        "duplicate": 2,
        "mismatch": 1,
        "needs_review": 1,
    }
    summary = client.get(f"{run_path}/summary", headers=headers)
    assert summary.status_code == 200
    assert summary.json()["total_results"] == 7
    assert summary.json()["classification_counts"] == execution.json()["classification_counts"]
    assert summary.json()["progress_percent"] == 100
    results = client.get(f"/api/v1/workspaces/{workspace['id']}/runs/{run_id}/results", headers=headers)
    assert results.status_code == 200
    assert results.json()["total"] == 7
    assert len(results.json()["items"]) == 7
    assert {result["classification"] for result in results.json()["items"]} == set(execution.json()["classification_counts"])
    assert results.json()["items"][0]["source_a"]["currency"] == "EUR"
    assert results.json()["items"][0]["source_a"]["reference"]
    assert results.json()["items"][0]["source_b"]["description"]
    paged = client.get(f"{run_path}/results?page=2&page_size=1&sort_by=amount&sort_order=desc", headers=headers)
    assert paged.json()["total"] == 7
    assert paged.json()["page"] == 2
    assert len(paged.json()["items"]) == 1
    filtered = client.get(
        f"{run_path}/results?q=INV-1001&classification=matched&source_side=A&from_date=2025-01-15&to_date=2025-01-15",
        headers=headers,
    )
    assert filtered.json()["total"] == 1
    repeated = client.post(f"/api/v1/workspaces/{workspace['id']}/runs/{run_id}/execute", headers=headers)
    assert repeated.status_code == 409


def test_failed_execution_marks_run_failed_without_partial_results(client, monkeypatch) -> None:
    import app.routers.runs as runs_router

    registration = _register(client, "execute-failure@example.test", "Finance")
    headers = _headers(registration["access_token"])
    workspace = client.get("/api/v1/workspaces", headers=headers).json()[0]
    providers = []
    for name in ("Bank", "Ledger"):
        provider = client.post(f"/api/v1/workspaces/{workspace['id']}/providers", headers=headers, json={
            "name": name, "provider_type": "mock_bank",
        }).json()
        providers.append(provider)
    created = client.post(f"/api/v1/workspaces/{workspace['id']}/runs", headers=headers, json={
        "name": "Failure run", "provider_ids": [providers[0]["id"], providers[1]["id"]],
        "start_date": "2025-01-01", "end_date": "2025-01-31",
    })
    run_id = created.json()["id"]

    def fail_matching(*_args, **_kwargs):
        raise RuntimeError("internal details")

    monkeypatch.setattr(runs_router, "classify_transactions", fail_matching)
    response = client.post(f"/api/v1/workspaces/{workspace['id']}/runs/{run_id}/execute", headers=headers)

    assert response.status_code == 500
    assert "internal details" not in response.text
    results = client.get(f"/api/v1/workspaces/{workspace['id']}/runs/{run_id}/results", headers=headers)
    assert results.status_code == 200
    assert results.json()["items"] == []
    listed = client.get(f"/api/v1/workspaces/{workspace['id']}/runs", headers=headers)
    assert listed.json()[0]["status"] == "failed"


def test_issue_status_ignore_reason_and_notes(client, monkeypatch, database_session) -> None:
    from app.provider_sync import DeterministicMockAdapter, MOCK_ADAPTERS

    monkeypatch.setitem(MOCK_ADAPTERS, "mock_ledger", DeterministicMockAdapter([]))
    registration = _register(client, "review-issue@example.test", "Finance")
    headers = _headers(registration["access_token"])
    workspace = client.get("/api/v1/workspaces", headers=headers).json()[0]
    providers = []
    for name, provider_type in (("Bank", "mock_bank"), ("Ledger", "mock_ledger")):
        provider = client.post(f"/api/v1/workspaces/{workspace['id']}/providers", headers=headers, json={
            "name": name, "provider_type": provider_type,
        }).json()
        providers.append(provider)
        assert client.post(
            f"/api/v1/workspaces/{workspace['id']}/providers/{provider['id']}/syncs", headers=headers,
        ).json()["status"] == "succeeded"
    run = client.post(f"/api/v1/workspaces/{workspace['id']}/runs", headers=headers, json={
        "name": "Missing ledger entries", "provider_ids": [providers[0]["id"], providers[1]["id"]],
        "start_date": "2025-01-01", "end_date": "2025-01-31",
    }).json()
    run_path = f"/api/v1/workspaces/{workspace['id']}/runs/{run['id']}"
    assert client.post(f"{run_path}/execute", headers=headers).status_code == 200
    result = client.get(f"{run_path}/results", headers=headers).json()["items"][0]
    conflicting_result = MatchResult(
        reconciliation_run_id=UUID(run["id"]),
        source_b_transaction_id=UUID(result["source_a_transaction_id"]),
        classification=MatchClassification.MISMATCH,
        issue_status=IssueStatus.OPEN,
        reason={},
    )
    database_session.add(conflicting_result)
    database_session.commit()
    status_path = f"{run_path}/results/{result['id']}/status"

    missing_reason = client.patch(status_path, headers=headers, json={"status": "ignored"})
    assert missing_reason.status_code == 422
    in_review = client.patch(status_path, headers=headers, json={"status": "in_review"})
    assert in_review.status_code == 200
    assert in_review.json()["issue_status"] == "in_review"
    note = client.post(f"{run_path}/results/{result['id']}/notes", headers=headers,
                       json={"body": "  Confirmed with the source team.  "})
    assert note.status_code == 201
    assert note.json()["body"] == "Confirmed with the source team."
    notes = client.get(f"{run_path}/results/{result['id']}/notes", headers=headers)
    assert [item["id"] for item in notes.json()] == [note.json()["id"]]
    ignored = client.patch(status_path, headers=headers, json={
        "status": "ignored", "reason": "Duplicate entry confirmed by accounting",
    })
    assert ignored.status_code == 200
    assert ignored.json()["is_final"] is True
    assert ignored.json()["issue_status"] == "ignored"
    reopened = client.patch(status_path, headers=headers, json={"status": "in_review"})
    assert reopened.status_code == 409
    conflicting_decision = client.patch(
        f"{run_path}/results/{conflicting_result.id}/status",
        headers=headers,
        json={"status": "resolved"},
    )
    assert conflicting_decision.status_code == 409
    history = client.get(f"{run_path}/history", headers=headers)
    assert history.status_code == 200
    event_types = [event["event_type"] for event in history.json()]
    assert "reconciliation_run.created" in event_types
    assert "reconciliation_run.executed" in event_types
    assert event_types.count("issue.status_changed") == 2
    assert "issue.note_added" in event_types
    assert all(event["actor_display_name"] == "review-issue" for event in history.json())
    exported = client.get(f"{run_path}/export.csv", headers=headers)
    assert exported.status_code == 200
    assert "text/csv" in exported.headers["content-type"]
    exported_rows = list(csv.DictReader(io.StringIO(exported.text)))
    summary = next(row for row in exported_rows if row["record_type"] == "summary")
    assert '"ignored_issues": 1' in summary["summary_json"]
    issue_row = next(row for row in exported_rows if row["result_id"] == result["id"])
    assert "Confirmed with the source team." in issue_row["notes_json"]
    assert "issue.status_changed" in issue_row["resolution_history_json"]
