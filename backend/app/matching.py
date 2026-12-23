"""Deterministic, side-effect-free reconciliation classification."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Mapping, Sequence
from uuid import UUID

from app.models import MatchClassification, Transaction


@dataclass(frozen=True)
class MatchDecision:
    classification: MatchClassification
    source_a_transaction_id: UUID | None
    source_b_transaction_id: UUID | None
    reason: dict[str, Any]


def classify_transactions(
    source_a: Sequence[Transaction],
    source_b: Sequence[Transaction],
    rules: Mapping[str, Any],
) -> list[MatchDecision]:
    """Classify two transaction sets using a run's immutable rules snapshot."""
    amount_tolerance = Decimal(str(rules.get("amount_tolerance", "0.50")))
    date_tolerance = int(rules.get("date_tolerance_days", 1))
    matching_fields = tuple(rules.get("matching_fields", ("reference",)))
    if amount_tolerance < 0 or date_tolerance < 0:
        raise ValueError("Matching tolerances cannot be negative.")
    if not matching_fields or any(field not in {"reference", "description"} for field in matching_fields):
        raise ValueError("Matching rules must enable reference and/or description.")

    a_rows = sorted(source_a, key=_transaction_order)
    b_rows = sorted(source_b, key=_transaction_order)
    comparisons = {
        (a.id, b.id): _compare(a, b, amount_tolerance, date_tolerance, matching_fields)
        for a in a_rows for b in b_rows
    }
    eligible_a: dict[UUID, list[Transaction]] = {
        a.id: [b for b in b_rows if comparisons[(a.id, b.id)]["eligible"]]
        for a in a_rows
    }
    eligible_b_count: dict[UUID, int] = {b.id: 0 for b in b_rows}
    for candidates in eligible_a.values():
        for candidate in candidates:
            eligible_b_count[candidate.id] += 1

    duplicate_a = _duplicate_groups(a_rows, matching_fields)
    duplicate_b = _duplicate_groups(b_rows, matching_fields)
    duplicate_a_ids = {row.id for group in duplicate_a for row in group}
    duplicate_b_ids = {row.id for group in duplicate_b for row in group}
    decisions: list[MatchDecision] = []
    handled_a: set[UUID] = set()
    handled_b: set[UUID] = set()

    for side, groups in (("source_a", duplicate_a), ("source_b", duplicate_b)):
        for group in groups:
            ids = [str(row.id) for row in group]
            for row in group:
                if side == "source_a":
                    candidates = [b for b in eligible_a[row.id] if b.id not in duplicate_b_ids]
                    decisions.append(MatchDecision(
                        MatchClassification.DUPLICATE, row.id, candidates[0].id if candidates else None,
                        {"duplicate_side": side, "duplicate_transaction_ids": ids,
                         "candidate_links": _candidate_links([row], candidates)},
                    ))
                    handled_a.add(row.id)
                    handled_b.update(candidate.id for candidate in candidates)
                else:
                    candidates = [a for a in a_rows if row in eligible_a[a.id] and a.id not in duplicate_a_ids]
                    decisions.append(MatchDecision(
                        MatchClassification.DUPLICATE, candidates[0].id if candidates else None, row.id,
                        {"duplicate_side": side, "duplicate_transaction_ids": ids,
                         "candidate_links": _candidate_links(candidates, [row])},
                    ))
                    handled_b.add(row.id)
                    handled_a.update(candidate.id for candidate in candidates)

    # Keep every viable edge when the graph is not one-to-one; never choose silently.
    for a in a_rows:
        if a.id in handled_a or a.id in duplicate_a_ids:
            continue
        candidates = [b for b in eligible_a[a.id] if b.id not in duplicate_b_ids]
        if not candidates:
            continue
        ambiguous = len(candidates) != 1 or eligible_b_count[candidates[0].id] != 1
        links = _candidate_links([a], candidates)
        decisions.append(MatchDecision(
            MatchClassification.NEEDS_REVIEW if ambiguous else MatchClassification.MATCHED,
            a.id,
            candidates[0].id if len(candidates) == 1 else None,
            {"comparisons": [comparisons[(a.id, b.id)] for b in candidates], "candidate_links": links},
        ))
        handled_a.add(a.id)
        handled_b.update(b.id for b in candidates)

    for a in a_rows:
        if a.id in handled_a or a.id in duplicate_a_ids:
            continue
        related = [
            b for b in b_rows
            if b.id not in duplicate_b_ids and comparisons[(a.id, b.id)]["identity_match"]
        ]
        if related:
            related.sort(key=lambda b: _mismatch_order(comparisons[(a.id, b.id)], b))
            classification = MatchClassification.NEEDS_REVIEW if len(related) > 1 else MatchClassification.MISMATCH
            decisions.append(MatchDecision(
                classification, a.id, related[0].id,
                {"comparisons": [comparisons[(a.id, b.id)] for b in related],
                 "candidate_links": _candidate_links([a], related)},
            ))
            handled_a.add(a.id)
            handled_b.update(b.id for b in related)
        else:
            decisions.append(MatchDecision(
                MatchClassification.MISSING_FROM_SOURCE_B, a.id, None,
                {"candidate_links": []},
            ))
            handled_a.add(a.id)

    for b in b_rows:
        if b.id not in handled_b and b.id not in duplicate_b_ids:
            decisions.append(MatchDecision(
                MatchClassification.MISSING_FROM_SOURCE_A, None, b.id,
                {"candidate_links": []},
            ))

    return decisions


def _compare(
    a: Transaction,
    b: Transaction,
    amount_tolerance: Decimal,
    date_tolerance: int,
    fields: tuple[str, ...],
) -> dict[str, Any]:
    identity_matches = {
        field: _normalized(getattr(a, field)) == _normalized(getattr(b, field))
        and bool(_normalized(getattr(a, field)))
        for field in fields
    }
    currency_match = a.currency == b.currency
    amount_difference = abs(Decimal(a.amount) - Decimal(b.amount))
    date_difference = abs((a.transaction_date - b.transaction_date).days)
    identity_match = any(identity_matches.values())
    amount_match = amount_difference <= amount_tolerance
    date_match = date_difference <= date_tolerance
    return {
        "source_a_transaction_id": str(a.id),
        "source_b_transaction_id": str(b.id),
        "currency_match": currency_match,
        "amount_difference": str(amount_difference),
        "amount_match": amount_match,
        "date_difference_days": date_difference,
        "date_match": date_match,
        "identity_matches": identity_matches,
        "identity_match": identity_match,
        "eligible": currency_match and amount_match and date_match and identity_match,
    }


def _duplicate_groups(rows: Sequence[Transaction], fields: tuple[str, ...]) -> list[list[Transaction]]:
    groups: dict[tuple[Any, ...], list[Transaction]] = {}
    for row in rows:
        key = (
            row.currency,
            row.transaction_date,
            Decimal(row.amount),
            *(_normalized(getattr(row, field)) for field in fields),
        )
        groups.setdefault(key, []).append(row)
    return [sorted(group, key=_transaction_order) for group in groups.values() if len(group) > 1]


def _candidate_links(a_rows: Sequence[Transaction], b_rows: Sequence[Transaction]) -> list[dict[str, str]]:
    return [
        {"source_a_transaction_id": str(a.id), "source_b_transaction_id": str(b.id)}
        for a in a_rows for b in b_rows
    ]


def _normalized(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _transaction_order(row: Transaction) -> tuple[date, str]:
    return row.transaction_date, str(row.id)


def _mismatch_order(comparison: dict[str, Any], candidate: Transaction) -> tuple[int, Decimal, int, str]:
    return (
        0 if comparison["currency_match"] else 1,
        Decimal(comparison["amount_difference"]),
        comparison["date_difference_days"],
        str(candidate.id),
    )

