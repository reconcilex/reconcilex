"""Request and response contracts for the foundation API."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import MembershipRole, RunStatus, SyncStatus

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
