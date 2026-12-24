"""Helpers for recording privacy-safe, workspace-scoped audit events."""

from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.models import AuditEvent


def record_audit_event(
    session: Session,
    *,
    workspace_id: UUID,
    reconciliation_run_id: UUID | None = None,
    actor_user_id: UUID | None,
    event_type: str,
    entity_type: str,
    entity_id: UUID | None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    """Stage an event without embedding credentials or transaction payloads."""
    event = AuditEvent(
        workspace_id=workspace_id,
        reconciliation_run_id=reconciliation_run_id,
        actor_user_id=actor_user_id,
        event_type=event_type,
        entity_type=entity_type,
        entity_id=entity_id,
        details=details or {},
    )
    session.add(event)
    return event
