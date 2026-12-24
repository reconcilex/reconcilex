"""Unit coverage for provider record normalization and synchronization."""

from datetime import date
from decimal import Decimal
import json

import pytest
from sqlalchemy import func, select

from app.models import ProviderConnection, ProviderSync, SyncStatus, Transaction, Workspace
from app.provider_poller import ProviderSyncPoller
from app.provider_sync import (
    DeterministicMockAdapter,
    ProviderSyncError,
    MOCK_ADAPTERS,
    normalize_record,
    sync_provider,
)


def test_normalize_record_converts_date_and_amount() -> None:
    transaction = normalize_record({
        "external_id": " tx-1 ", "transaction_date": "2025-03-10", "amount": "12.3400", "currency": "EUR"
    })

    assert transaction.external_id == "tx-1"
    assert transaction.transaction_date == date(2025, 3, 10)
    assert transaction.amount == Decimal("12.3400")


@pytest.mark.parametrize("overrides", [
    {"external_id": " "}, {"transaction_date": "10/03/2025"}, {"amount": "NaN"},
    {"currency": "eur"}, {"currency": "EURO"}, {"amount": "1.00001"},
])
def test_normalize_record_rejects_invalid_values(overrides: dict[str, str]) -> None:
    record = {"external_id": "tx-1", "transaction_date": "2025-03-10", "amount": "12.34", "currency": "EUR"}
    record.update(overrides)

    with pytest.raises(ProviderSyncError):
        normalize_record(record)


def test_sync_upserts_repeat_fetches_without_duplicate_transactions(database_session) -> None:
    workspace = Workspace(name="Finance", slug="finance")
    database_session.add(workspace)
    database_session.flush()
    provider = ProviderConnection(workspace_id=workspace.id, name="Bank", provider_type="mock_bank")
    database_session.add(provider)
    database_session.flush()

    first = sync_provider(database_session, provider)
    database_session.commit()
    initial_count = database_session.scalar(select(func.count()).select_from(Transaction))
    second = sync_provider(database_session, provider)
    database_session.commit()

    assert first.status is SyncStatus.SUCCEEDED
    assert second.status is SyncStatus.SUCCEEDED
    assert initial_count == 6
    assert database_session.scalar(select(func.count()).select_from(Transaction)) == 6
    assert database_session.scalar(select(func.count()).select_from(ProviderSync)) == 2


def test_invalid_batch_is_recorded_failed_without_partial_transactions(database_session, monkeypatch) -> None:
    workspace = Workspace(name="Finance", slug="finance")
    database_session.add(workspace)
    database_session.flush()
    provider = ProviderConnection(workspace_id=workspace.id, name="Bank", provider_type="mock_bank")
    database_session.add(provider)
    database_session.flush()
    monkeypatch.setitem(MOCK_ADAPTERS, "mock_bank", DeterministicMockAdapter([
        {"external_id": "valid", "transaction_date": "2025-03-10", "amount": "1.00", "currency": "EUR"},
        {"external_id": "invalid", "transaction_date": "bad-date", "amount": "2.00", "currency": "EUR"},
    ]))

    result = sync_provider(database_session, provider)
    database_session.commit()

    assert result.status is SyncStatus.FAILED
    assert database_session.scalar(select(func.count()).select_from(Transaction)) == 0
    assert database_session.scalar(select(func.count()).select_from(ProviderSync)) == 1


def test_configured_mock_failure_is_safe_and_does_not_persist_transactions(database_session) -> None:
    workspace = Workspace(name="Finance", slug="finance")
    database_session.add(workspace)
    database_session.flush()
    provider = ProviderConnection(
        workspace_id=workspace.id,
        name="Bank",
        provider_type="mock_bank",
        configuration={"simulate_failure": True, "api_key": "sensitive-test-token"},
    )
    database_session.add(provider)
    database_session.flush()

    result = sync_provider(database_session, provider)
    database_session.commit()

    assert result.status is SyncStatus.FAILED
    assert result.records_received == 0
    assert result.records_accepted == 0
    assert result.error_message == "Provider synchronization failed. Check provider configuration and retry."
    assert database_session.scalar(select(func.count()).select_from(Transaction)) == 0


def test_poller_syncs_only_active_providers(database_session, database_session_factory) -> None:
    workspace = Workspace(name="Finance", slug="finance")
    database_session.add(workspace)
    database_session.flush()
    active = ProviderConnection(workspace_id=workspace.id, name="Active", provider_type="mock_bank")
    inactive = ProviderConnection(workspace_id=workspace.id, name="Inactive", provider_type="mock_bank", is_active=False)
    database_session.add_all([active, inactive])
    database_session.commit()
    poller = ProviderSyncPoller(database_session_factory, interval_seconds=300)

    completed = poller.run_once()

    assert completed == 1
    active_syncs = database_session.scalar(select(func.count()).select_from(ProviderSync).where(
        ProviderSync.provider_connection_id == active.id
    ))
    inactive_syncs = database_session.scalar(select(func.count()).select_from(ProviderSync).where(
        ProviderSync.provider_connection_id == inactive.id
    ))
    assert active_syncs == 1
    assert inactive_syncs == 0
    snapshot = poller.snapshot()
    assert snapshot["cycles_started"] == 1
    assert snapshot["cycles_completed"] == 1
    assert snapshot["provider_attempts"] == 1
    assert snapshot["successful_syncs"] == 1
    assert snapshot["failed_syncs"] == 0
    assert snapshot["last_cycle_finished_at"] is not None


def test_poller_counts_failed_provider_syncs(database_session, database_session_factory) -> None:
    workspace = Workspace(name="Finance", slug="finance")
    database_session.add(workspace)
    database_session.flush()
    provider = ProviderConnection(
        workspace_id=workspace.id,
        name="Broken bank",
        provider_type="mock_bank",
        configuration={"simulate_failure": True},
    )
    database_session.add(provider)
    database_session.commit()
    poller = ProviderSyncPoller(database_session_factory, interval_seconds=300)

    poller.run_once()

    snapshot = poller.snapshot()
    assert snapshot["provider_attempts"] == 1
    assert snapshot["successful_syncs"] == 0
    assert snapshot["failed_syncs"] == 1


def test_sync_logs_are_structured_and_do_not_include_credentials(database_session, caplog) -> None:
    workspace = Workspace(name="Finance", slug="finance")
    database_session.add(workspace)
    database_session.flush()
    provider = ProviderConnection(
        workspace_id=workspace.id,
        name="Private provider name",
        provider_type="mock_bank",
        configuration={"api_key": "sensitive-test-token"},
    )
    database_session.add(provider)
    database_session.flush()

    with caplog.at_level("INFO", logger="reconcilex.events"):
        result = sync_provider(database_session, provider)

    assert result.status is SyncStatus.SUCCEEDED
    event = next(json.loads(record.message) for record in caplog.records if "provider_sync.completed" in record.message)
    assert event["event"] == "provider_sync.completed"
    assert event["provider_type"] == "mock_bank"
    assert event["records_received"] == 6
    assert "sensitive-test-token" not in caplog.text
    assert "Private provider name" not in caplog.text


def test_failed_attempt_does_not_advance_last_successful_checkpoint(database_session, monkeypatch) -> None:
    workspace = Workspace(name="Finance", slug="finance")
    database_session.add(workspace)
    database_session.flush()
    provider = ProviderConnection(workspace_id=workspace.id, name="Bank", provider_type="mock_bank")
    database_session.add(provider)
    database_session.flush()

    class CheckpointAdapter:
        def __init__(self) -> None:
            self.checkpoints: list[str | None] = []
            self.responses = [
                ([{"external_id": "tx-1", "transaction_date": "2025-03-10", "amount": "1.00", "currency": "EUR"}], "checkpoint-good"),
                ([{"external_id": "invalid", "transaction_date": "bad-date", "amount": "2.00", "currency": "EUR"}], "checkpoint-bad"),
                ([{"external_id": "tx-1", "transaction_date": "2025-03-10", "amount": "1.00", "currency": "EUR"}], "checkpoint-next"),
            ]

        def fetch(self, configuration, checkpoint):
            self.checkpoints.append(checkpoint)
            return self.responses.pop(0)

    adapter = CheckpointAdapter()
    monkeypatch.setitem(MOCK_ADAPTERS, "mock_bank", adapter)

    first = sync_provider(database_session, provider)
    database_session.commit()
    failed = sync_provider(database_session, provider)
    database_session.commit()
    retried = sync_provider(database_session, provider)
    database_session.commit()

    assert first.status is SyncStatus.SUCCEEDED
    assert failed.status is SyncStatus.FAILED
    assert retried.status is SyncStatus.SUCCEEDED
    assert adapter.checkpoints == [None, "checkpoint-good", "checkpoint-good"]

