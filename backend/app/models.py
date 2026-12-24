"""SQLAlchemy persistence model for the ReconcileX first release."""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Base class for all persisted entities."""


class Timestamped:
    """Common creation and update timestamps."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class IdModel:
    """UUID primary key shared by application entities."""

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class MembershipRole(str, enum.Enum):
    ADMIN = "admin"
    ANALYST = "analyst"
    MANAGER = "manager"


class SyncStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class RunStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class MatchClassification(str, enum.Enum):
    MATCHED = "matched"
    MISSING_FROM_SOURCE_A = "missing_from_source_a"
    MISSING_FROM_SOURCE_B = "missing_from_source_b"
    DUPLICATE = "duplicate"
    MISMATCH = "mismatch"
    NEEDS_REVIEW = "needs_review"


class IssueStatus(str, enum.Enum):
    OPEN = "open"
    IN_REVIEW = "in_review"
    RESOLVED = "resolved"
    IGNORED = "ignored"


def enum_type(enum_class: type[enum.Enum]) -> Enum:
    """Store enums as portable validated strings rather than database-native types."""
    return Enum(enum_class, native_enum=False, create_constraint=True, validate_strings=True)


class User(IdModel, Timestamped, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)


class Workspace(IdModel, Timestamped, Base):
    __tablename__ = "workspaces"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)


class Membership(IdModel, Timestamped, Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id", name="uq_membership_workspace_user"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[MembershipRole] = mapped_column(enum_type(MembershipRole), nullable=False)


class ProviderConnection(IdModel, Timestamped, Base):
    __tablename__ = "provider_connections"
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_provider_workspace_name"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(100), nullable=False)
    credentials_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    configuration: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)


class ProviderSync(IdModel, Timestamped, Base):
    __tablename__ = "provider_syncs"

    provider_connection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("provider_connections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[SyncStatus] = mapped_column(enum_type(SyncStatus), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checkpoint: Mapped[str | None] = mapped_column(String(500), nullable=True)
    records_received: Mapped[int] = mapped_column(default=0, nullable=False)
    records_accepted: Mapped[int] = mapped_column(default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class Transaction(IdModel, Timestamped, Base):
    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("provider_connection_id", "stable_key", name="uq_transaction_provider_stable_key"),
        CheckConstraint("char_length(currency) = 3", name="ck_transaction_currency_length"),
    )

    provider_connection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("provider_connections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stable_key: Mapped[str] = mapped_column(String(512), nullable=False)
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(19, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    reference: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    counterparty: Mapped[str | None] = mapped_column(String(255), nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class ReconciliationRun(IdModel, Timestamped, Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (CheckConstraint("start_date <= end_date", name="ck_run_date_range"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[RunStatus] = mapped_column(enum_type(RunStatus), nullable=False)
    rules_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class RunSource(IdModel, Base):
    __tablename__ = "run_sources"
    __table_args__ = (UniqueConstraint("reconciliation_run_id", "provider_connection_id", name="uq_run_source"),)

    reconciliation_run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("reconciliation_runs.id", ondelete="CASCADE"), nullable=False
    )
    provider_connection_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("provider_connections.id"), nullable=False
    )
    source_position: Mapped[str] = mapped_column(String(1), nullable=False)


class MatchResult(IdModel, Timestamped, Base):
    __tablename__ = "match_results"
    __table_args__ = (
        CheckConstraint(
            "source_a_transaction_id IS NOT NULL OR source_b_transaction_id IS NOT NULL",
            name="ck_match_result_has_transaction",
        ),
        Index(
            "uq_final_source_a_match",
            "reconciliation_run_id",
            "source_a_transaction_id",
            unique=True,
            postgresql_where=text("is_final AND source_a_transaction_id IS NOT NULL"),
            sqlite_where=text("is_final AND source_a_transaction_id IS NOT NULL"),
        ),
        Index(
            "uq_final_source_b_match",
            "reconciliation_run_id",
            "source_b_transaction_id",
            unique=True,
            postgresql_where=text("is_final AND source_b_transaction_id IS NOT NULL"),
            sqlite_where=text("is_final AND source_b_transaction_id IS NOT NULL"),
        ),
    )

    reconciliation_run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("reconciliation_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_a_transaction_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("transactions.id"), nullable=True)
    source_b_transaction_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("transactions.id"), nullable=True)
    classification: Mapped[MatchClassification] = mapped_column(
        enum_type(MatchClassification), nullable=False, index=True
    )
    issue_status: Mapped[IssueStatus | None] = mapped_column(enum_type(IssueStatus), nullable=True, index=True)
    reason: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    is_final: Mapped[bool] = mapped_column(default=False, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id"), nullable=True)
    ignored_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class IssueNote(IdModel, Timestamped, Base):
    __tablename__ = "issue_notes"

    match_result_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("match_results.id", ondelete="CASCADE"), nullable=False, index=True
    )
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id"), nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)


class AuditEvent(IdModel, Base):
    __tablename__ = "audit_events"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reconciliation_run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("reconciliation_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

