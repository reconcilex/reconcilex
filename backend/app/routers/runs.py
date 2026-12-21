"""Workspace-scoped reconciliation run setup."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit_event
from app.database import get_db_session
from app.dependencies import get_current_user, get_workspace_membership
from app.models import ProviderConnection, ReconciliationRun, RunSource, RunStatus, User
from app.schemas import CreateReconciliationRunRequest, ReconciliationRunResponse

router = APIRouter(prefix="/workspaces/{workspace_id}/runs", tags=["reconciliation runs"])


@router.get("", response_model=list[ReconciliationRunResponse])
def list_reconciliation_runs(
    workspace_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> list[ReconciliationRunResponse]:
    """List runs visible in the selected workspace, newest first."""
    get_workspace_membership(workspace_id, current_user, session)
    runs = session.scalars(
        select(ReconciliationRun)
        .where(ReconciliationRun.workspace_id == workspace_id)
        .order_by(ReconciliationRun.created_at.desc())
    ).all()
    return [ReconciliationRunResponse.model_validate(run) for run in runs]


@router.post("", response_model=ReconciliationRunResponse, status_code=status.HTTP_201_CREATED)
def create_reconciliation_run(
    workspace_id: UUID,
    payload: CreateReconciliationRunRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> ReconciliationRunResponse:
    """Create a pending run with an immutable matching-rule snapshot."""
    get_workspace_membership(workspace_id, current_user, session)
    providers = session.scalars(select(ProviderConnection).where(
        ProviderConnection.workspace_id == workspace_id,
        ProviderConnection.id.in_(payload.provider_ids),
    )).all()
    if len(providers) != 2:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Both providers must belong to this workspace.")
    if any(not provider.is_active for provider in providers):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Both providers must be active.")

    run = ReconciliationRun(
        workspace_id=workspace_id,
        created_by_user_id=current_user.id,
        name=payload.name,
        start_date=payload.start_date,
        end_date=payload.end_date,
        status=RunStatus.PENDING,
        rules_snapshot={
            "currency_matching": True,
            "amount_matching": True,
            "amount_tolerance": str(payload.amount_tolerance),
            "date_matching": True,
            "date_tolerance_days": payload.date_tolerance_days,
            "matching_fields": list(payload.matching_fields),
        },
    )
    session.add(run)
    session.flush()
    for position, provider_id in enumerate(payload.provider_ids):
        session.add(RunSource(
            reconciliation_run_id=run.id,
            provider_connection_id=provider_id,
            source_position="A" if position == 0 else "B",
        ))
    record_audit_event(
        session,
        workspace_id=workspace_id,
        actor_user_id=current_user.id,
        event_type="reconciliation_run.created",
        entity_type="reconciliation_run",
        entity_id=run.id,
        details={"provider_ids": [str(provider_id) for provider_id in payload.provider_ids]},
    )
    session.commit()
    session.refresh(run)
    return ReconciliationRunResponse.model_validate(run)
