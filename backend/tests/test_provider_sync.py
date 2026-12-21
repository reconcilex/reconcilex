"""Unit coverage for provider record normalization and synchronization."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models import ProviderConnection, ProviderSync, SyncStatus, Transaction, Workspace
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
    assert initial_count == 2
    assert database_session.scalar(select(func.count()).select_from(Transaction)) == 2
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

