"""On-demand workspace-authorized CSV exports."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime
from decimal import Decimal
from io import StringIO
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit_event
from app.database import get_db_session
from app.dependencies import get_current_user, get_workspace_membership
from app.models import AuditEvent, IssueNote, MatchResult, ReconciliationRun, Transaction, User

router = APIRouter(prefix="/workspaces/{workspace_id}/runs", tags=["exports"])

CSV_FIELDS = [
    "record_type", "run_id", "run_name", "run_status", "start_date", "end_date",
    "rules_snapshot", "summary_json", "result_id", "classification", "issue_status", "is_final",
    "source_a_transaction_id", "source_a_date", "source_a_amount", "source_a_currency",
    "source_a_reference", "source_a_description", "source_a_counterparty",
    "source_b_transaction_id", "source_b_date", "source_b_amount", "source_b_currency",
    "source_b_reference", "source_b_description", "source_b_counterparty",
    "resolved_at", "resolved_by", "ignored_reason", "notes_json", "resolution_history_json",
]


@router.get("/{run_id}/export.csv", response_class=Response)
def export_run_csv(
    workspace_id: UUID,
    run_id: UUID,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> Response:
    """Generate and return a run summary, rules, results, notes, and history as CSV."""
    get_workspace_membership(workspace_id, current_user, session)
    run = session.scalar(select(ReconciliationRun).where(
        ReconciliationRun.id == run_id,
        ReconciliationRun.workspace_id == workspace_id,
    ))
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reconciliation run was not found.")
    results = session.scalars(
        select(MatchResult)
        .where(MatchResult.reconciliation_run_id == run_id)
        .order_by(MatchResult.created_at, MatchResult.id)
    ).all()
    transaction_ids = {
        transaction_id
        for result in results
        for transaction_id in (result.source_a_transaction_id, result.source_b_transaction_id)
        if transaction_id is not None
    }
    transactions = {
        transaction.id: transaction
        for transaction in session.scalars(select(Transaction).where(Transaction.id.in_(transaction_ids))).all()
    } if transaction_ids else {}

    rows: list[dict[str, object]] = []
    counts: dict[str, int] = {}
    for result in results:
        counts[result.classification.value] = counts.get(result.classification.value, 0) + 1
    rows.append({
        "record_type": "summary",
        "run_id": run.id,
        "run_name": run.name,
        "run_status": run.status.value,
        "start_date": run.start_date,
        "end_date": run.end_date,
        "rules_snapshot": _json(run.rules_snapshot),
        "summary_json": _json({
            "total_results": len(results),
            "classification_counts": counts,
            "open_issues": sum(result.issue_status is not None and result.issue_status.value in {"open", "in_review"} for result in results),
            "resolved_issues": sum(result.issue_status is not None and result.issue_status.value == "resolved" for result in results),
            "ignored_issues": sum(result.issue_status is not None and result.issue_status.value == "ignored" for result in results),
        }),
    })

    for result in results:
        notes = session.scalars(
            select(IssueNote).where(IssueNote.match_result_id == result.id)
            .order_by(IssueNote.created_at, IssueNote.id)
        ).all()
        history_rows = session.execute(
            select(AuditEvent, User.display_name, User.email)
            .outerjoin(User, User.id == AuditEvent.actor_user_id)
            .where(
                AuditEvent.workspace_id == workspace_id,
                AuditEvent.reconciliation_run_id == run_id,
                AuditEvent.entity_type == "match_result",
                AuditEvent.entity_id == result.id,
            )
            .order_by(AuditEvent.occurred_at, AuditEvent.id)
        ).all()
        a = transactions.get(result.source_a_transaction_id)
        b = transactions.get(result.source_b_transaction_id)
        rows.append({
            "record_type": "result",
            "run_id": run.id,
            "run_name": run.name,
            "run_status": run.status.value,
            "start_date": run.start_date,
            "end_date": run.end_date,
            "rules_snapshot": _json(run.rules_snapshot),
            "result_id": result.id,
            "classification": result.classification.value,
            "issue_status": result.issue_status.value if result.issue_status else None,
            "is_final": result.is_final,
            "source_a_transaction_id": a.id if a else None,
            "source_a_date": a.transaction_date if a else None,
            "source_a_amount": a.amount if a else None,
            "source_a_currency": a.currency if a else None,
            "source_a_reference": a.reference if a else None,
            "source_a_description": a.description if a else None,
            "source_a_counterparty": a.counterparty if a else None,
            "source_b_transaction_id": b.id if b else None,
            "source_b_date": b.transaction_date if b else None,
            "source_b_amount": b.amount if b else None,
            "source_b_currency": b.currency if b else None,
            "source_b_reference": b.reference if b else None,
            "source_b_description": b.description if b else None,
            "source_b_counterparty": b.counterparty if b else None,
            "resolved_at": result.resolved_at,
            "resolved_by": str(result.resolved_by_user_id) if result.resolved_by_user_id else None,
            "ignored_reason": result.ignored_reason,
            "notes_json": _json([{
                "id": note.id,
                "author_user_id": note.author_user_id,
                "body": note.body,
                "created_at": note.created_at,
            } for note in notes]),
            "resolution_history_json": _json([{
                "event_type": event.event_type,
                "actor_display_name": display_name,
                "actor_email": email,
                "occurred_at": event.occurred_at,
                "details": event.details,
            } for event, display_name, email in history_rows]),
        })

    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _csv_value(value) for key, value in row.items()})
    record_audit_event(
        session,
        workspace_id=workspace_id,
        reconciliation_run_id=run_id,
        actor_user_id=current_user.id,
        event_type="reconciliation_run.exported",
        entity_type="reconciliation_run",
        entity_id=run_id,
        details={"format": "csv", "result_count": len(results)},
    )
    session.commit()
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="reconcilex-run-{run_id}.csv"'},
    )


def _json(value: object) -> str:
    def serialize(item: object) -> str:
        if isinstance(item, (datetime, date, Decimal, UUID)):
            return str(item)
        raise TypeError(f"Unsupported JSON export value: {type(item).__name__}")

    return json.dumps(value, default=serialize, sort_keys=True)


def _csv_value(value: object) -> str | int | float:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (UUID, date, datetime, Decimal, int, float)):
        return str(value)
    text = str(value)
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text

