"""Workspace-scoped dashboard totals and provider health."""

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db_session
from app.dependencies import get_current_user, get_workspace_membership
from app.models import (
    IssueStatus,
    MatchClassification,
    MatchResult,
    ProviderConnection,
    ProviderSync,
    ReconciliationRun,
    RunStatus,
    SyncStatus,
    User,
)
from app.schemas import DashboardResponse, ProviderHealthResponse, ReconciliationRunResponse

router = APIRouter(prefix="/workspaces/{workspace_id}/dashboard", tags=["dashboard"])


@router.get("", response_model=DashboardResponse)
def get_dashboard(
    workspace_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> DashboardResponse:
    """Return workspace totals, recent runs, and latest provider sync health."""
    get_workspace_membership(workspace_id, current_user, session)
    run_query = select(ReconciliationRun).where(ReconciliationRun.workspace_id == workspace_id)
    runs = session.scalars(run_query.order_by(ReconciliationRun.created_at.desc())).all()
    providers = session.scalars(
        select(ProviderConnection)
        .where(ProviderConnection.workspace_id == workspace_id)
        .order_by(ProviderConnection.name)
    ).all()
    matched_results = session.scalar(
        select(func.count()).select_from(MatchResult)
        .join(ReconciliationRun, ReconciliationRun.id == MatchResult.reconciliation_run_id)
        .where(
            ReconciliationRun.workspace_id == workspace_id,
            MatchResult.classification == MatchClassification.MATCHED,
        )
    ) or 0
    open_issues = session.scalar(
        select(func.count()).select_from(MatchResult)
        .join(ReconciliationRun, ReconciliationRun.id == MatchResult.reconciliation_run_id)
        .where(
            ReconciliationRun.workspace_id == workspace_id,
            MatchResult.issue_status.in_([IssueStatus.OPEN, IssueStatus.IN_REVIEW]),
        )
    ) or 0

    provider_health: list[ProviderHealthResponse] = []
    for provider in providers:
        latest = session.scalar(
            select(ProviderSync)
            .where(ProviderSync.provider_connection_id == provider.id)
            .order_by(ProviderSync.started_at.desc(), ProviderSync.id.desc())
            .limit(1)
        )
        last_successful_at = session.scalar(
            select(ProviderSync.finished_at)
            .where(
                ProviderSync.provider_connection_id == provider.id,
                ProviderSync.status == SyncStatus.SUCCEEDED,
            )
            .order_by(ProviderSync.finished_at.desc())
            .limit(1)
        )
        provider_health.append(ProviderHealthResponse(
            provider_id=provider.id,
            name=provider.name,
            provider_type=provider.provider_type,
            is_active=provider.is_active,
            latest_sync_status=latest.status if latest else None,
            latest_sync_at=latest.finished_at if latest else None,
            last_successful_sync_at=last_successful_at,
        ))

    return DashboardResponse(
        workspace_id=workspace_id,
        total_runs=len(runs),
        completed_runs=sum(run.status is RunStatus.COMPLETED for run in runs),
        pending_runs=sum(run.status in {RunStatus.PENDING, RunStatus.RUNNING} for run in runs),
        failed_runs=sum(run.status is RunStatus.FAILED for run in runs),
        matched_results=matched_results,
        open_issues=open_issues,
        provider_connections=len(providers),
        providers_with_successful_sync=sum(item.last_successful_sync_at is not None for item in provider_health),
        recent_runs=[ReconciliationRunResponse.model_validate(run) for run in runs[:5]],
        provider_health=provider_health,
    )
