"""Guardrails: each kind of bad draft is caught; a correct one passes."""

from datetime import date
from decimal import Decimal

import pytest

from riq_pipeline.guardrails import DraftFacts, check

FACTS = DraftFacts(txn_ref="UPI684866618892", refund=Decimal("12000.00"), compensation=Decimal("700.00"),
                   total=Decimal("12700.00"), txn_date=date(2026, 11, 20), rbi_deadline=date(2026, 11, 21),
                   delay_days=7, tat_days=1, as_of=date(2026, 11, 28), credit_by=date(2026, 11, 29))
IDS = ["TAT2019-UPI-4A", "IOS2021-ESCALATION"]
CLAUSE_TEXTS = ["UPI ... auto reversal latest on T + 1 day. ₹100/- per day if delay is beyond T + 1 day.",
                "Paraphrase: ... does not reply within 30 days ..."]
GOOD = ("Dear Customer, your UPI payment of 20 November 2026 (ref UPI684866618892) was debited but not "
        "credited, and it was not reversed by 21 November 2026, 7 days late. We will credit the refund of "
        "Rs 12,000.00 and compensation of Rs 700.00 (₹100 per day), a total of Rs 12,700.00, by "
        "29 November 2026. If the bank does not reply within 30 days you can escalate to the RBI Ombudsman.")


def run(body: str = GOOD, citations=("TAT2019-UPI-4A",), deadline=date(2026, 11, 29)):
    return check([body], list(citations), deadline, FACTS, IDS, CLAUSE_TEXTS)


def test_correct_draft_passes() -> None:
    assert run() == []


@pytest.mark.parametrize(("old", "new", "error"), [
    ("Rs 700.00 (", "Rs 750.00 (", "'Rs 750.00' is not one of the computed amounts"),
    ("Rs 12,000.00", "Rs 5,00,000", "'Rs 5,00,000' is not one of the computed amounts"),
    ("the refund of Rs 12,000.00 and ", "", "the refund Rs 12,000.00 is not stated"),
    ("29 November 2026", "30 November 2026", "'30 November 2026' is not one of the computed dates"),
    ("20 November 2026", "20 November", "has no year"),
    ("7 days late", "9 days late", "'9 days' is not a computed or cited number of days"),
])
def test_wrong_numbers_and_dates_are_caught(old: str, new: str, error: str) -> None:
    errors = run(GOOD.replace(old, new))
    assert any(error in e for e in errors), errors


def test_deadline_field_must_be_the_credit_by_date() -> None:
    assert any("credit-by" in e for e in run(deadline=date(2026, 12, 5)))


def test_invented_or_missing_citations_are_caught() -> None:
    assert run(citations=("RBI-MADE-UP-1",)) == ["citation 'RBI-MADE-UP-1' was not retrieved"]
    assert run(citations=()) == ["no clause is cited"]


def test_placeholders_and_raw_pii_are_caught() -> None:
    errors = run(GOOD.replace("Dear Customer", "Dear <PERSON_1>"))
    assert "placeholder <PERSON_1> must not appear in a reply" in errors
    errors = run(GOOD + " Call us back on 9876543210, Mr. Ramesh Iyer.")
    assert "personal data found (PHONE)" in errors and "personal data found (PERSON)" in errors
    assert not any("9876543210" in e or "Ramesh" in e for e in errors)  # errors never echo PII


def test_compensation_must_appear_only_when_owed() -> None:
    no_comp = FACTS.model_copy(update={"compensation": Decimal("0.00"), "total": Decimal("12000.00")})
    body = "Dear Customer, we will refund Rs 12,000.00 by 29 November 2026 for UPI684866618892."
    assert check([body], ["TAT2019-UPI-4A"], date(2026, 11, 29), no_comp, IDS, CLAUSE_TEXTS) == []
    # Saying "Rs 0.00 compensation" is fine; claiming the old Rs 700.00 is not.
    assert check([body + " Compensation: Rs 0.00."], ["TAT2019-UPI-4A"], date(2026, 11, 29),
                 no_comp, IDS, CLAUSE_TEXTS) == []
    assert check([body + " Compensation: Rs 700.00."], ["TAT2019-UPI-4A"], date(2026, 11, 29),
                 no_comp, IDS, CLAUSE_TEXTS) == ["amount 'Rs 700.00' is not one of the computed amounts"]
