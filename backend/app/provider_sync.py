"""Provider adapter contracts and deterministic transaction synchronization."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from threading import Lock
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ProviderConnection, ProviderSync, SyncStatus, Transaction
from app.observability import log_event


@dataclass(frozen=True)
class NormalizedTransaction:
    external_id: str
    transaction_date: date
    amount: Decimal
    currency: str
    description: str | None = None
    reference: str | None = None
    counterparty: str | None = None
    source_payload: dict[str, Any] | None = None


class ProviderAdapter(Protocol):
    """Fetch provider records and return the checkpoint after the fetched page."""

    def fetch(self, configuration: dict[str, Any], checkpoint: str | None) -> tuple[list[dict[str, Any]], str | None]: ...


class DeterministicMockAdapter:
    """Small repeatable adapter used for local development and tests."""

    def __init__(self, dataset: list[dict[str, Any]]) -> None:
        self.dataset = dataset

    def fetch(self, configuration: dict[str, Any], checkpoint: str | None) -> tuple[list[dict[str, Any]], str | None]:
        if configuration.get("simulate_failure") is True:
            raise ProviderSyncError("Configured deterministic mock failure.")
        return [dict(record) for record in self.dataset], checkpoint


MOCK_ADAPTERS: dict[str, ProviderAdapter] = {
    "mock_bank": DeterministicMockAdapter([
        {"external_id": "bank-exact", "transaction_date": "2025-01-15", "amount": "125.00", "currency": "EUR", "description": "Office supplies", "reference": "INV-1001"},
        {"external_id": "bank-missing", "transaction_date": "2025-01-16", "amount": "42.50", "currency": "EUR", "description": "Transport", "reference": "TR-204"},
        {"external_id": "bank-duplicate-1", "transaction_date": "2025-01-18", "amount": "20.00", "currency": "EUR", "description": "Duplicate charge", "reference": "DUP-200"},
        {"external_id": "bank-duplicate-2", "transaction_date": "2025-01-18", "amount": "20.00", "currency": "EUR", "description": "Duplicate charge", "reference": "DUP-200"},
        {"external_id": "bank-mismatch", "transaction_date": "2025-01-20", "amount": "90.00", "currency": "EUR", "description": "Service fee", "reference": "MIS-300"},
        {"external_id": "bank-ambiguous", "transaction_date": "2025-01-22", "amount": "60.00", "currency": "EUR", "description": "Shared reference", "reference": "AMB-400"},
    ]),
    "mock_ledger": DeterministicMockAdapter([
        {"external_id": "ledger-exact", "transaction_date": "2025-01-15", "amount": "125.00", "currency": "EUR", "description": "Office supplies", "reference": "INV-1001"},
        {"external_id": "ledger-missing", "transaction_date": "2025-01-17", "amount": "14.00", "currency": "EUR", "description": "Bank-only adjustment", "reference": "LED-ONLY"},
        {"external_id": "ledger-mismatch", "transaction_date": "2025-01-20", "amount": "100.00", "currency": "EUR", "description": "Service fee", "reference": "MIS-300"},
        {"external_id": "ledger-ambiguous-1", "transaction_date": "2025-01-22", "amount": "60.00", "currency": "EUR", "description": "Candidate one", "reference": "AMB-400"},
        {"external_id": "ledger-ambiguous-2", "transaction_date": "2025-01-23", "amount": "60.00", "currency": "EUR", "description": "Candidate two", "reference": "AMB-400"},
    ]),
}

_provider_sync_lock = Lock()


class ProviderSyncError(ValueError):
    """Provider is unsupported or returned records outside the normalized contract."""


def normalize_record(record: dict[str, Any]) -> NormalizedTransaction:
    """Validate and normalize a raw provider record before persistence."""
    external_id = record.get("external_id")
    if not isinstance(external_id, str) or not external_id.strip():
        raise ProviderSyncError("Transaction external_id must be a non-empty string.")
    currency = record.get("currency")
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha() or not currency.isupper():
        raise ProviderSyncError("Transaction currency must be a three-letter uppercase ISO currency code.")
    try:
        transaction_date = date.fromisoformat(record["transaction_date"])
        amount = Decimal(str(record["amount"]))
    except (KeyError, TypeError, ValueError, InvalidOperation) as error:
        raise ProviderSyncError("Transaction date or amount is invalid.") from error
    if not amount.is_finite() or amount.as_tuple().exponent < -4:
        raise ProviderSyncError("Transaction amount must be finite with at most four decimal places.")
    for field in ("description", "reference", "counterparty"):
        if record.get(field) is not None and not isinstance(record[field], str):
            raise ProviderSyncError(f"Transaction {field} must be a string when provided.")
    return NormalizedTransaction(
        external_id=external_id.strip(), transaction_date=transaction_date, amount=amount,
        currency=currency, description=record.get("description"), reference=record.get("reference"),
        counterparty=record.get("counterparty"), source_payload=record.get("source_payload", record),
    )


def sync_provider(session: Session, provider: ProviderConnection) -> ProviderSync:
    """Atomically normalize and upsert one complete provider fetch."""
    with _provider_sync_lock:
        return _sync_provider_locked(session, provider)


def _sync_provider_locked(session: Session, provider: ProviderConnection) -> ProviderSync:
    started_at = datetime.now(timezone.utc)
    sync = ProviderSync(provider_connection_id=provider.id, status=SyncStatus.RUNNING, started_at=started_at)
    session.add(sync)
    session.flush()
    try:
        adapter = MOCK_ADAPTERS.get(provider.provider_type)
        if adapter is None:
            raise ProviderSyncError("No adapter is registered for this provider type.")
        last_success = session.scalar(
            select(ProviderSync)
            .where(ProviderSync.provider_connection_id == provider.id,
                   ProviderSync.status == SyncStatus.SUCCEEDED)
            .order_by(ProviderSync.started_at.desc(), ProviderSync.id.desc())
            .limit(1)
        )
        raw_records, checkpoint = adapter.fetch(
            provider.configuration, last_success.checkpoint if last_success else None
        )
        normalized = [normalize_record(record) for record in raw_records]
        for item in normalized:
            transaction = session.scalar(select(Transaction).where(
                Transaction.provider_connection_id == provider.id,
                Transaction.stable_key == item.external_id,
            ))
            if transaction is None:
                transaction = Transaction(provider_connection_id=provider.id, stable_key=item.external_id)
                session.add(transaction)
            transaction.external_id = item.external_id
            transaction.transaction_date = item.transaction_date
            transaction.amount = item.amount
            transaction.currency = item.currency
            transaction.description = item.description
            transaction.reference = item.reference
            transaction.counterparty = item.counterparty
            transaction.source_payload = item.source_payload
            transaction.synced_at = started_at
        sync.checkpoint = checkpoint
        sync.records_received = len(raw_records)
        sync.records_accepted = len(normalized)
        sync.status = SyncStatus.SUCCEEDED
        sync.finished_at = datetime.now(timezone.utc)
        session.flush()
        log_event(
            "provider_sync.completed",
            provider_type=provider.provider_type,
            status=sync.status.value,
            records_received=sync.records_received,
            records_accepted=sync.records_accepted,
            duration_ms=int((sync.finished_at - started_at).total_seconds() * 1000),
        )
    except Exception:
        session.rollback()
        finished_at = datetime.now(timezone.utc)
        failed = ProviderSync(
            provider_connection_id=provider.id, status=SyncStatus.FAILED, started_at=started_at,
            finished_at=finished_at,
            error_message="Provider synchronization failed. Check provider configuration and retry.",
        )
        session.add(failed)
        session.flush()
        log_event(
            "provider_sync.failed",
            provider_type=provider.provider_type,
            status=failed.status.value,
            records_received=0,
            records_accepted=0,
            duration_ms=int((finished_at - started_at).total_seconds() * 1000),
        )
        return failed
    return sync

