"""Workspace-scoped reconciliation run setup."""

from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlalchemy.orm import Session

from app.audit import record_audit_event
from app.database import get_db_session
from app.dependencies import get_current_user, get_workspace_membership
from app.models import (
    AuditEvent,
    IssueStatus,
    IssueNote,
    MatchClassification,
    MatchResult,
    ProviderConnection,
    ReconciliationRun,
    RunSource,
    RunStatus,
    Transaction,
    User,
)
from app.schemas import (
    CreateReconciliationRunRequest,
    MatchResultResponse,
    PaginatedMatchResultsResponse,
    CreateIssueNoteRequest,
    IssueNoteResponse,
    ReconciliationExecutionResponse,
    ReconciliationRunResponse,
    ReconciliationSummaryResponse,
    RunHistoryEventResponse,
    TransactionSummaryResponse,
    UpdateIssueStatusRequest,
)
from app.matching import classify_transactions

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
        reconciliation_run_id=run.id,
        actor_user_id=current_user.id,
        event_type="reconciliation_run.created",
        entity_type="reconciliation_run",
        entity_id=run.id,
        details={"provider_ids": [str(provider_id) for provider_id in payload.provider_ids]},
    )
    session.commit()
    session.refresh(run)
    return ReconciliationRunResponse.model_validate(run)


@router.post("/{run_id}/execute", response_model=ReconciliationExecutionResponse)
def execute_reconciliation_run(
    workspace_id: UUID,
    run_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> ReconciliationExecutionResponse:
    """Claim and execute a pending run, then persist its result set atomically."""
    get_workspace_membership(workspace_id, current_user, session)
    run = session.scalar(select(ReconciliationRun).where(
        ReconciliationRun.id == run_id,
        ReconciliationRun.workspace_id == workspace_id,
    ))
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reconciliation run was not found.")
    claim = session.execute(
        update(ReconciliationRun)
        .where(
            ReconciliationRun.id == run_id,
            ReconciliationRun.workspace_id == workspace_id,
            ReconciliationRun.status == RunStatus.PENDING,
        )
        .values(status=RunStatus.RUNNING)
    )
    if claim.rowcount != 1:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only pending runs can be executed.")
    session.commit()

    try:
        sources = session.scalars(
            select(RunSource)
            .where(RunSource.reconciliation_run_id == run_id)
            .order_by(RunSource.source_position)
        ).all()
        source_ids = {source.source_position: source.provider_connection_id for source in sources}
        if set(source_ids) != {"A", "B"}:
            raise ValueError("Run must have exactly one provider assigned to each source.")
        source_a = session.scalars(select(Transaction).where(
            Transaction.provider_connection_id == source_ids["A"],
            Transaction.transaction_date >= run.start_date,
            Transaction.transaction_date <= run.end_date,
        ).order_by(Transaction.transaction_date, Transaction.stable_key)).all()
        source_b = session.scalars(select(Transaction).where(
            Transaction.provider_connection_id == source_ids["B"],
            Transaction.transaction_date >= run.start_date,
            Transaction.transaction_date <= run.end_date,
        ).order_by(Transaction.transaction_date, Transaction.stable_key)).all()
        decisions = classify_transactions(source_a, source_b, run.rules_snapshot)
        persisted_results = [
            MatchResult(
                reconciliation_run_id=run_id,
                source_a_transaction_id=decision.source_a_transaction_id,
                source_b_transaction_id=decision.source_b_transaction_id,
                classification=decision.classification,
                issue_status=None if decision.classification is MatchClassification.MATCHED else IssueStatus.OPEN,
                reason=decision.reason,
                is_final=False,
            )
            for decision in decisions
        ]
        session.add_all(persisted_results)
        completed_run = session.get(ReconciliationRun, run_id)
        assert completed_run is not None
        completed_run.status = RunStatus.COMPLETED
        completed_run.completed_at = datetime.now(timezone.utc)
        completed_run.failure_message = None
        record_audit_event(
            session,
            workspace_id=workspace_id,
            reconciliation_run_id=run_id,
            actor_user_id=current_user.id,
            event_type="reconciliation_run.executed",
            entity_type="reconciliation_run",
            entity_id=run_id,
            details={"result_count": len(persisted_results)},
        )
        session.commit()
    except Exception as error:
        session.rollback()
        failed_run = session.get(ReconciliationRun, run_id)
        if failed_run is not None and failed_run.status is RunStatus.RUNNING:
            failed_run.status = RunStatus.FAILED
            failed_run.failure_message = "Reconciliation execution failed. No partial results were saved."
            record_audit_event(
                session,
                workspace_id=workspace_id,
                reconciliation_run_id=run_id,
                actor_user_id=current_user.id,
                event_type="reconciliation_run.failed",
                entity_type="reconciliation_run",
                entity_id=run_id,
                details={},
            )
            session.commit()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Reconciliation execution failed. No partial results were saved.",
        ) from error

    counts = Counter(decision.classification.value for decision in decisions)
    return ReconciliationExecutionResponse(
        run_id=run_id,
        status=RunStatus.COMPLETED,
        result_count=len(decisions),
        classification_counts=dict(sorted(counts.items())),
    )


@router.get("/{run_id}/results", response_model=PaginatedMatchResultsResponse)
def list_run_results(
    workspace_id: UUID,
    run_id: UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    q: str | None = Query(default=None, max_length=200),
    classification: MatchClassification | None = None,
    issue_status: IssueStatus | None = None,
    min_amount: Decimal | None = None,
    max_amount: Decimal | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    source_side: str | None = Query(default=None, pattern="^(A|B)$"),
    sort_by: str = Query(default="date", pattern="^(date|amount|classification|created_at)$"),
    sort_order: str = Query(default="asc", pattern="^(asc|desc)$"),
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> PaginatedMatchResultsResponse:
    """Search, sort, filter, and paginate persisted run results."""
    get_workspace_membership(workspace_id, current_user, session)
    run = session.scalar(select(ReconciliationRun.id).where(
        ReconciliationRun.id == run_id,
        ReconciliationRun.workspace_id == workspace_id,
    ))
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reconciliation run was not found.")
    if min_amount is not None and max_amount is not None and min_amount > max_amount:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="min_amount must not exceed max_amount.")
    if from_date is not None and to_date is not None and from_date > to_date:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="from_date must be on or before to_date.")
    source_a = aliased(Transaction)
    source_b = aliased(Transaction)
    query = (
        select(MatchResult)
        .outerjoin(source_a, source_a.id == MatchResult.source_a_transaction_id)
        .outerjoin(source_b, source_b.id == MatchResult.source_b_transaction_id)
        .where(MatchResult.reconciliation_run_id == run_id)
    )
    if classification is not None:
        query = query.where(MatchResult.classification == classification)
    if issue_status is not None:
        query = query.where(MatchResult.issue_status == issue_status)
    amount_ranges = []
    date_ranges = []
    for source in (source_a, source_b):
        amount_bounds = []
        if min_amount is not None:
            amount_bounds.append(source.amount >= min_amount)
        if max_amount is not None:
            amount_bounds.append(source.amount <= max_amount)
        if amount_bounds:
            amount_ranges.append(and_(*amount_bounds))
        date_bounds = []
        if from_date is not None:
            date_bounds.append(source.transaction_date >= from_date)
        if to_date is not None:
            date_bounds.append(source.transaction_date <= to_date)
        if date_bounds:
            date_ranges.append(and_(*date_bounds))
    if amount_ranges:
        query = query.where(or_(*amount_ranges))
    if date_ranges:
        query = query.where(or_(*date_ranges))
    if source_side == "A":
        query = query.where(source_a.id.is_not(None))
    elif source_side == "B":
        query = query.where(source_b.id.is_not(None))
    if q:
        pattern = f"%{q.strip().casefold()}%"
        query = query.where(or_(
            func.lower(func.coalesce(source_a.description, "")).like(pattern),
            func.lower(func.coalesce(source_b.description, "")).like(pattern),
            func.lower(func.coalesce(source_a.reference, "")).like(pattern),
            func.lower(func.coalesce(source_b.reference, "")).like(pattern),
            func.lower(func.coalesce(source_a.counterparty, "")).like(pattern),
            func.lower(func.coalesce(source_b.counterparty, "")).like(pattern),
        ))

    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    sort_columns = {
        "date": func.coalesce(source_a.transaction_date, source_b.transaction_date),
        "amount": func.coalesce(source_a.amount, source_b.amount),
        "classification": MatchResult.classification,
        "created_at": MatchResult.created_at,
    }
    order_column = sort_columns[sort_by]
    query = query.order_by(order_column.desc() if sort_order == "desc" else order_column.asc(), MatchResult.id)
    results = session.scalars(query.offset((page - 1) * page_size).limit(page_size)).all()
    transaction_ids = {
        transaction_id
        for result in results
        for transaction_id in (result.source_a_transaction_id, result.source_b_transaction_id)
        if transaction_id is not None
    }
    transactions = {
        transaction.id: TransactionSummaryResponse.model_validate(transaction)
        for transaction in session.scalars(select(Transaction).where(Transaction.id.in_(transaction_ids))).all()
    } if transaction_ids else {}
    items = [
        MatchResultResponse.model_validate(result).model_copy(update={
            "source_a": transactions.get(result.source_a_transaction_id),
            "source_b": transactions.get(result.source_b_transaction_id),
        })
        for result in results
    ]
    return PaginatedMatchResultsResponse(
        items=items,
        page=page,
        page_size=page_size,
        total=total,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.patch("/{run_id}/results/{result_id}/status", response_model=MatchResultResponse)
def update_issue_status(
    workspace_id: UUID,
    run_id: UUID,
    result_id: UUID,
    payload: UpdateIssueStatusRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> MatchResultResponse:
    """Change an issue status while preserving run-level final decision integrity."""
    get_workspace_membership(workspace_id, current_user, session)
    result = _workspace_run_result(session, workspace_id, run_id, result_id)
    if result.issue_status is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Matched results do not have review status.")
    if result.issue_status in {IssueStatus.RESOLVED, IssueStatus.IGNORED}:
        if result.issue_status is payload.status:
            return MatchResultResponse.model_validate(result)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Final issue decisions cannot be changed.")

    becomes_final = payload.status in {IssueStatus.RESOLVED, IssueStatus.IGNORED}
    if becomes_final:
        transaction_conditions = []
        if result.source_a_transaction_id is not None:
            transaction_conditions.extend([
                MatchResult.source_a_transaction_id == result.source_a_transaction_id,
                MatchResult.source_b_transaction_id == result.source_a_transaction_id,
            ])
        if result.source_b_transaction_id is not None:
            transaction_conditions.extend([
                MatchResult.source_a_transaction_id == result.source_b_transaction_id,
                MatchResult.source_b_transaction_id == result.source_b_transaction_id,
            ])
        conflicting = session.scalar(select(MatchResult.id).where(
            MatchResult.reconciliation_run_id == run_id,
            MatchResult.is_final.is_(True),
            MatchResult.id != result_id,
            or_(*transaction_conditions),
        ).limit(1))
        if conflicting is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail="A transaction already has a final decision in this run.")

    previous_status = result.issue_status
    result.issue_status = payload.status
    result.is_final = becomes_final
    if becomes_final:
        result.resolved_at = datetime.now(timezone.utc)
        result.resolved_by_user_id = current_user.id
    else:
        result.resolved_at = None
        result.resolved_by_user_id = None
    result.ignored_reason = payload.reason if payload.status is IssueStatus.IGNORED else None
    record_audit_event(
        session,
        workspace_id=workspace_id,
        reconciliation_run_id=run_id,
        actor_user_id=current_user.id,
        event_type="issue.status_changed",
        entity_type="match_result",
        entity_id=result.id,
        details={
            "previous_status": previous_status.value,
            "status": payload.status.value,
            "reason": payload.reason if payload.status is IssueStatus.IGNORED else None,
        },
    )
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="A transaction already has a final decision in this run.") from error
    session.refresh(result)
    return MatchResultResponse.model_validate(result)


@router.get("/{run_id}/results/{result_id}/notes", response_model=list[IssueNoteResponse])
def list_issue_notes(
    workspace_id: UUID,
    run_id: UUID,
    result_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> list[IssueNoteResponse]:
    get_workspace_membership(workspace_id, current_user, session)
    result = _workspace_run_result(session, workspace_id, run_id, result_id)
    notes = session.scalars(
        select(IssueNote).where(IssueNote.match_result_id == result.id)
        .order_by(IssueNote.created_at, IssueNote.id)
    ).all()
    return [IssueNoteResponse.model_validate(note) for note in notes]


@router.post("/{run_id}/results/{result_id}/notes", response_model=IssueNoteResponse,
             status_code=status.HTTP_201_CREATED)
def add_issue_note(
    workspace_id: UUID,
    run_id: UUID,
    result_id: UUID,
    payload: CreateIssueNoteRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> IssueNoteResponse:
    get_workspace_membership(workspace_id, current_user, session)
    result = _workspace_run_result(session, workspace_id, run_id, result_id)
    if result.issue_status is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Notes can only be added to review issues.")
    note = IssueNote(match_result_id=result.id, author_user_id=current_user.id, body=payload.body)
    session.add(note)
    session.flush()
    record_audit_event(
        session,
        workspace_id=workspace_id,
        reconciliation_run_id=run_id,
        actor_user_id=current_user.id,
        event_type="issue.note_added",
        entity_type="issue_note",
        entity_id=note.id,
        details={"match_result_id": str(result.id)},
    )
    session.commit()
    session.refresh(note)
    return IssueNoteResponse.model_validate(note)


@router.get("/{run_id}/history", response_model=list[RunHistoryEventResponse])
def get_run_history(
    workspace_id: UUID,
    run_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> list[RunHistoryEventResponse]:
    """Return timestamped run events with actor attribution."""
    get_workspace_membership(workspace_id, current_user, session)
    run_exists = session.scalar(select(ReconciliationRun.id).where(
        ReconciliationRun.id == run_id,
        ReconciliationRun.workspace_id == workspace_id,
    ))
    if run_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reconciliation run was not found.")
    rows = session.execute(
        select(AuditEvent, User.display_name, User.email)
        .outerjoin(User, User.id == AuditEvent.actor_user_id)
        .where(
            AuditEvent.workspace_id == workspace_id,
            AuditEvent.reconciliation_run_id == run_id,
        )
        .order_by(AuditEvent.occurred_at, AuditEvent.id)
    ).all()
    return [
        RunHistoryEventResponse(
            id=event.id,
            event_type=event.event_type,
            entity_type=event.entity_type,
            entity_id=event.entity_id,
            actor_user_id=event.actor_user_id,
            actor_display_name=display_name,
            actor_email=email,
            occurred_at=event.occurred_at,
            details=event.details,
        )
        for event, display_name, email in rows
    ]


@router.get("/{run_id}/summary", response_model=ReconciliationSummaryResponse)
def get_run_summary(
    workspace_id: UUID,
    run_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> ReconciliationSummaryResponse:
    """Return run totals and review progress for the selected workspace."""
    get_workspace_membership(workspace_id, current_user, session)
    run = session.scalar(select(ReconciliationRun).where(
        ReconciliationRun.id == run_id,
        ReconciliationRun.workspace_id == workspace_id,
    ))
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reconciliation run was not found.")
    grouped = session.execute(
        select(MatchResult.classification, func.count())
        .where(MatchResult.reconciliation_run_id == run_id)
        .group_by(MatchResult.classification)
    ).all()
    classification_counts = {classification.value: count for classification, count in grouped}
    total_results = sum(classification_counts.values())
    open_issues = session.scalar(select(func.count()).select_from(MatchResult).where(
        MatchResult.reconciliation_run_id == run_id,
        MatchResult.issue_status.in_([IssueStatus.OPEN, IssueStatus.IN_REVIEW]),
    )) or 0
    resolved_issues = session.scalar(select(func.count()).select_from(MatchResult).where(
        MatchResult.reconciliation_run_id == run_id,
        MatchResult.issue_status == IssueStatus.RESOLVED,
    )) or 0
    ignored_issues = session.scalar(select(func.count()).select_from(MatchResult).where(
        MatchResult.reconciliation_run_id == run_id,
        MatchResult.issue_status == IssueStatus.IGNORED,
    )) or 0
    return ReconciliationSummaryResponse(
        run_id=run.id,
        status=run.status,
        total_results=total_results,
        classification_counts=dict(sorted(classification_counts.items())),
        open_issues=open_issues,
        resolved_issues=resolved_issues,
        ignored_issues=ignored_issues,
        progress_percent=100 if run.status is RunStatus.COMPLETED else 0,
    )


def _workspace_run_result(
    session: Session, workspace_id: UUID, run_id: UUID, result_id: UUID
) -> MatchResult:
    result = session.scalar(
        select(MatchResult)
        .join(ReconciliationRun, ReconciliationRun.id == MatchResult.reconciliation_run_id)
        .where(
            ReconciliationRun.id == run_id,
            ReconciliationRun.workspace_id == workspace_id,
            MatchResult.id == result_id,
        )
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run result was not found.")
    return result
