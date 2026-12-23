"""Deterministic matching unit tests for Milestone 3."""

from datetime import date
from decimal import Decimal
from uuid import UUID

from app.matching import classify_transactions
from app.models import MatchClassification


def transaction(
    identifier: int,
    *,
    day: str = "2025-01-15",
    amount: str = "100.00",
    currency: str = "EUR",
    reference: str | None = "REF-1",
    description: str | None = "Invoice payment",
):
    return type("TransactionStub", (), {
        "id": UUID(int=identifier),
        "transaction_date": date.fromisoformat(day),
        "amount": Decimal(amount),
        "currency": currency,
        "reference": reference,
        "description": description,
    })()


def rules(**overrides):
    return {
        "amount_tolerance": "0.50",
        "date_tolerance_days": 1,
        "matching_fields": ["reference"],
        **overrides,
    }


def test_match_applies_amount_date_and_casefolded_reference_rules() -> None:
    source_a = [transaction(1, amount="100.50")]
    source_b = [transaction(2, day="2025-01-16", amount="100.00", reference=" ref-1 ")]

    results = classify_transactions(source_a, source_b, rules())

    assert len(results) == 1
    assert results[0].classification is MatchClassification.MATCHED
    assert results[0].reason["comparisons"][0]["amount_difference"] == "0.50"
    assert results[0].reason["comparisons"][0]["date_difference_days"] == 1


def test_currency_mismatch_is_not_matched_and_keeps_explanation() -> None:
    results = classify_transactions(
        [transaction(1)], [transaction(2, currency="USD")], rules()
    )

    assert results[0].classification is MatchClassification.MISMATCH
    comparison = results[0].reason["comparisons"][0]
    assert comparison["currency_match"] is False
    assert comparison["amount_match"] is True


def test_amount_outside_tolerance_is_mismatch() -> None:
    results = classify_transactions(
        [transaction(1)], [transaction(2, amount="101.00")], rules()
    )

    assert results[0].classification is MatchClassification.MISMATCH
    assert results[0].reason["comparisons"][0]["amount_match"] is False


def test_unrelated_records_are_classified_as_missing_from_each_side() -> None:
    results = classify_transactions(
        [transaction(1, reference="A")], [transaction(2, reference="B")], rules()
    )

    assert [result.classification for result in results] == [
        MatchClassification.MISSING_FROM_SOURCE_B,
        MatchClassification.MISSING_FROM_SOURCE_A,
    ]


def test_multiple_candidates_are_retained_for_review() -> None:
    results = classify_transactions(
        [transaction(1)], [transaction(2), transaction(3, day="2025-01-16")], rules()
    )

    assert len(results) == 1
    assert results[0].classification is MatchClassification.NEEDS_REVIEW
    assert {link["source_b_transaction_id"] for link in results[0].reason["candidate_links"]} == {
        str(UUID(int=2)), str(UUID(int=3)),
    }


def test_duplicate_records_are_classified_without_discarding_candidates() -> None:
    results = classify_transactions(
        [transaction(1), transaction(2)], [transaction(3)], rules()
    )

    duplicates = [result for result in results if result.classification is MatchClassification.DUPLICATE]
    assert len(duplicates) == 2
    assert all(result.reason["candidate_links"] for result in duplicates)


def test_description_matching_can_be_enabled() -> None:
    results = classify_transactions(
        [transaction(1, reference=None, description="  Supplier invoice ")],
        [transaction(2, reference=None, description="supplier   invoice")],
        rules(matching_fields=["description"]),
    )

    assert results[0].classification is MatchClassification.MATCHED
