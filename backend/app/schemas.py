"""Request and response contracts for the foundation API."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import IssueStatus, MatchClassification, MembershipRole, RunStatus, SyncStatus

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    display_name: str
    is_active: bool


class RegisterRequest(BaseModel):
    email: str = Field(max_length=320)
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=12, max_length=128)
    workspace_name: str = Field(min_length=1, max_length=200)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("A valid email address is required.")
        return normalized

    @field_validator("display_name", "workspace_name")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("This field cannot be blank.")
        return normalized


class LoginRequest(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class AuthenticatedUserResponse(AccessTokenResponse):
    user: UserResponse


class WorkspaceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str


class MembershipResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    user_id: UUID
    role: MembershipRole
    email: str
    display_name: str


class WorkspaceWithMembershipResponse(WorkspaceResponse):
    role: MembershipRole


class AddMembershipRequest(BaseModel):
    email: str = Field(max_length=320)
    role: MembershipRole

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class UpdateMembershipRequest(BaseModel):
    role: MembershipRole


class ProviderConnectionResponse(BaseModel):
    """Safe provider representation; credentials are intentionally absent."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    name: str
    provider_type: str
    configuration: dict[str, Any]
    is_active: bool


class CreateProviderConnectionRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    provider_type: str = Field(min_length=1, max_length=100)
    configuration: dict[str, Any] = Field(default_factory=dict)
    credentials: dict[str, Any] | None = None

    @field_validator("name", "provider_type")
    @classmethod
    def strip_provider_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("This field cannot be blank.")
        return normalized


class UpdateProviderConnectionRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    configuration: dict[str, Any] | None = None
    credentials: dict[str, Any] | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def strip_provider_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Provider name cannot be blank.")
        return normalized


class ProviderSyncResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    provider_connection_id: UUID
    status: SyncStatus
    started_at: datetime
    finished_at: datetime | None
    checkpoint: str | None
    records_received: int
    records_accepted: int
    error_message: str | None
    last_successful_sync_at: datetime | None = None


class CreateReconciliationRunRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    provider_ids: list[UUID] = Field(min_length=2, max_length=2)
    start_date: date
    end_date: date
    matching_fields: list[str] = Field(default_factory=lambda: ["reference"])
    date_tolerance_days: int = Field(default=1, ge=0, le=31)
    amount_tolerance: Decimal = Field(default=Decimal("0.50"), ge=0, max_digits=19, decimal_places=4)

    @field_validator("name")
    @classmethod
    def normalize_run_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Run name cannot be blank.")
        return normalized

    @field_validator("matching_fields")
    @classmethod
    def validate_matching_fields(cls, value: list[str]) -> list[str]:
        allowed = {"reference", "description"}
        if not value or len(value) != len(set(value)) or not set(value).issubset(allowed):
            raise ValueError("Matching fields must contain reference and/or description, without duplicates.")
        return value

    @model_validator(mode="after")
    def validate_run_definition(self) -> "CreateReconciliationRunRequest":
        if self.provider_ids[0] == self.provider_ids[1]:
            raise ValueError("A reconciliation run requires two distinct providers.")
        if self.start_date > self.end_date:
            raise ValueError("Run start_date must be on or before end_date.")
        return self


class ReconciliationRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    created_by_user_id: UUID | None
    name: str
    start_date: date
    end_date: date
    status: RunStatus
    rules_snapshot: dict[str, Any]
    created_at: datetime


class ReconciliationExecutionResponse(BaseModel):
    run_id: UUID
    status: RunStatus
    result_count: int
    classification_counts: dict[str, int]


class MatchResultResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    reconciliation_run_id: UUID
    source_a_transaction_id: UUID | None
    source_b_transaction_id: UUID | None
    classification: MatchClassification
    issue_status: IssueStatus | None
    reason: dict[str, Any]
    is_final: bool
    source_a: "TransactionSummaryResponse | None" = None
    source_b: "TransactionSummaryResponse | None" = None


class PaginatedMatchResultsResponse(BaseModel):
    items: list[MatchResultResponse]
    page: int
    page_size: int
    total: int
    total_pages: int


class TransactionSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    transaction_date: date
    amount: Decimal
    currency: str
    description: str | None
    reference: str | None
    counterparty: str | None


class UpdateIssueStatusRequest(BaseModel):
    status: IssueStatus
    reason: str | None = Field(default=None, max_length=1000)

    @field_validator("reason")
    @classmethod
    def trim_reason(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def require_ignore_reason(self) -> "UpdateIssueStatusRequest":
        if self.status is IssueStatus.IGNORED and not self.reason:
            raise ValueError("A reason is required when ignoring an issue.")
        return self


class CreateIssueNoteRequest(BaseModel):
    body: str = Field(min_length=1, max_length=5000)

    @field_validator("body")
    @classmethod
    def trim_note_body(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Note cannot be blank.")
        return normalized


class IssueNoteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    match_result_id: UUID
    author_user_id: UUID | None
    body: str
    created_at: datetime


class RunHistoryEventResponse(BaseModel):
    id: UUID
    event_type: str
    entity_type: str
    entity_id: UUID | None
    actor_user_id: UUID | None
    actor_display_name: str | None
    actor_email: str | None
    occurred_at: datetime
    details: dict[str, Any]


class ProviderHealthResponse(BaseModel):
    provider_id: UUID
    name: str
    provider_type: str
    is_active: bool
    latest_sync_status: SyncStatus | None
    latest_sync_at: datetime | None
    last_successful_sync_at: datetime | None


class ProviderPollingHealthResponse(BaseModel):
    """Process-level provider polling counters without connection details."""

    enabled: bool
    running: bool
    interval_seconds: int
    cycles_started: int
    cycles_completed: int
    provider_attempts: int
    successful_syncs: int
    failed_syncs: int
    cycle_errors: int
    last_cycle_started_at: datetime | None
    last_cycle_finished_at: datetime | None


class DashboardResponse(BaseModel):
    workspace_id: UUID
    total_runs: int
    completed_runs: int
    pending_runs: int
    failed_runs: int
    matched_results: int
    open_issues: int
    provider_connections: int
    providers_with_successful_sync: int
    recent_runs: list[ReconciliationRunResponse]
    provider_health: list[ProviderHealthResponse]


class ReconciliationSummaryResponse(BaseModel):
    run_id: UUID
    status: RunStatus
    total_results: int
    classification_counts: dict[str, int]
    open_issues: int
    resolved_issues: int
    ignored_issues: int
    progress_percent: int
