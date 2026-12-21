"""Workspace-scoped provider configuration routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_audit_event
from app.database import get_db_session
from app.dependencies import get_current_user, get_workspace_membership, require_workspace_roles
from app.models import Membership, MembershipRole, ProviderConnection, ProviderSync, SyncStatus, User
from app.provider_credentials import CredentialConfigurationError, encrypt_credentials
from app.schemas import (
    CreateProviderConnectionRequest,
    ProviderConnectionResponse,
    ProviderSyncResponse,
    UpdateProviderConnectionRequest,
)
from app.provider_sync import sync_provider

router = APIRouter(prefix="/workspaces/{workspace_id}/providers", tags=["providers"])
admin_only = require_workspace_roles(MembershipRole.ADMIN)


@router.get("", response_model=list[ProviderConnectionResponse])
def list_provider_connections(
    workspace_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> list[ProviderConnectionResponse]:
    """List provider connections without exposing their credentials."""
    get_workspace_membership(workspace_id, current_user, session)
    providers = session.scalars(
        select(ProviderConnection)
        .where(ProviderConnection.workspace_id == workspace_id)
        .order_by(ProviderConnection.name)
    ).all()
    return [ProviderConnectionResponse.model_validate(provider) for provider in providers]


@router.post("", response_model=ProviderConnectionResponse, status_code=status.HTTP_201_CREATED)
def create_provider_connection(
    workspace_id: UUID,
    payload: CreateProviderConnectionRequest,
    admin: Membership = Depends(admin_only),
    session: Session = Depends(get_db_session),
) -> ProviderConnectionResponse:
    """Create an administrator-managed provider connection."""
    provider = ProviderConnection(
        workspace_id=workspace_id,
        name=payload.name,
        provider_type=payload.provider_type,
        configuration=payload.configuration,
        credentials_encrypted=_encrypt_or_reject(payload.credentials),
    )
    session.add(provider)
    try:
        session.flush()
        record_audit_event(
            session,
            workspace_id=workspace_id,
            actor_user_id=admin.user_id,
            event_type="provider.created",
            entity_type="provider_connection",
            entity_id=provider.id,
            details={"provider_type": provider.provider_type, "has_credentials": payload.credentials is not None},
        )
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Provider name already exists in this workspace.") from error
    session.refresh(provider)
    return ProviderConnectionResponse.model_validate(provider)


@router.patch("/{provider_id}", response_model=ProviderConnectionResponse)
def update_provider_connection(
    workspace_id: UUID,
    provider_id: UUID,
    payload: UpdateProviderConnectionRequest,
    admin: Membership = Depends(admin_only),
    session: Session = Depends(get_db_session),
) -> ProviderConnectionResponse:
    """Update safe configuration or replace/clear encrypted credentials."""
    provider = session.scalar(
        select(ProviderConnection).where(
            ProviderConnection.id == provider_id,
            ProviderConnection.workspace_id == workspace_id,
        )
    )
    if provider is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider connection was not found.")

    changed_fields: list[str] = []
    if payload.name is not None:
        provider.name = payload.name
        changed_fields.append("name")
    if payload.configuration is not None:
        provider.configuration = payload.configuration
        changed_fields.append("configuration")
    if payload.is_active is not None:
        provider.is_active = payload.is_active
        changed_fields.append("is_active")
    if "credentials" in payload.model_fields_set:
        provider.credentials_encrypted = _encrypt_or_reject(payload.credentials)
        changed_fields.append("credentials")

    record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_user_id=admin.user_id,
        event_type="provider.updated",
        entity_type="provider_connection",
        entity_id=provider.id,
        details={"changed_fields": changed_fields},
    )
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Provider name already exists in this workspace.") from error
    session.refresh(provider)
    return ProviderConnectionResponse.model_validate(provider)


@router.post("/{provider_id}/syncs", response_model=ProviderSyncResponse)
def run_provider_sync(
    workspace_id: UUID,
    provider_id: UUID,
    admin: Membership = Depends(admin_only),
    session: Session = Depends(get_db_session),
) -> ProviderSyncResponse:
    """Fetch and persist one provider batch; failed attempts remain visible."""
    provider = session.scalar(select(ProviderConnection).where(
        ProviderConnection.id == provider_id,
        ProviderConnection.workspace_id == workspace_id,
    ))
    if provider is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider connection was not found.")
    if not provider.is_active:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Inactive providers cannot be synchronized.")

    sync = sync_provider(session, provider)
    record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_user_id=admin.user_id,
        event_type="provider.sync_completed" if sync.status.value == "succeeded" else "provider.sync_failed",
        entity_type="provider_sync",
        entity_id=sync.id,
        details={
            "provider_id": str(provider.id),
            "status": sync.status.value,
            "records_received": sync.records_received,
            "records_accepted": sync.records_accepted,
        },
    )
    session.commit()
    session.refresh(sync)
    return _sync_response(session, sync)


@router.get("/{provider_id}/syncs/latest", response_model=ProviderSyncResponse)
def get_latest_provider_sync(
    workspace_id: UUID,
    provider_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> ProviderSyncResponse:
    """Return the latest sync attempt for a provider in the caller's workspace."""
    get_workspace_membership(workspace_id, current_user, session)
    provider = session.scalar(select(ProviderConnection).where(
        ProviderConnection.id == provider_id,
        ProviderConnection.workspace_id == workspace_id,
    ))
    if provider is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider connection was not found.")
    latest = session.scalar(
        select(ProviderSync)
        .where(ProviderSync.provider_connection_id == provider.id)
        .order_by(ProviderSync.started_at.desc(), ProviderSync.id.desc())
        .limit(1)
    )
    if latest is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider has no sync attempts.")
    return _sync_response(session, latest)


def _sync_response(session: Session, sync: ProviderSync) -> ProviderSyncResponse:
    last_successful_sync_at = session.scalar(
        select(ProviderSync.finished_at)
        .where(
            ProviderSync.provider_connection_id == sync.provider_connection_id,
            ProviderSync.status == SyncStatus.SUCCEEDED,
        )
        .order_by(ProviderSync.finished_at.desc())
        .limit(1)
    )
    response = ProviderSyncResponse.model_validate(sync)
    return response.model_copy(update={"last_successful_sync_at": last_successful_sync_at})


def _encrypt_or_reject(credentials: dict | None) -> str | None:
    if credentials is None:
        return None
    try:
        return encrypt_credentials(credentials)
    except CredentialConfigurationError as error:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)) from error
