"""Fee and card cases: the right RBI paragraph by loan sanction date and account type."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from riq_pipeline import clause_selection as cs
from riq_pipeline import signals
from riq_pipeline.money import IST
from riq_pipeline.rbi_clauses import load_clauses
from riq_pipeline.retrieve import retrieve
from riq_pipeline.schemas import MistakeType as M
from riq_pipeline.schemas import VerifiedFacts
from riq_pipeline.verify import MIN_BALANCE_FEE, verify

from tests.fakes import FakeBank, account, customer, loan, txn
from tests.test_retrieve import FakeML, FakeStore

CLAUSES = load_clauses()
RECEIVED = datetime.fromisoformat("2026-11-28T10:00:00+05:30")
DAY_BEFORE, FIRST_DAY = date(2024, 9, 30), date(2024, 10, 1)


def _loan_fee(sanctioned_on: date | None, loan_type: str | None = "personal") -> VerifiedFacts:
    t = txn(10, "FEE", "2500.00", description="Loan documentation charges - LN1",
            at=datetime(2026, 11, 2, 9, 0, tzinfo=IST))
    bank = FakeBank([customer(1, [account(10)], [loan(5, 10, "LN1", sanctioned_on, loan_type)])], [t])
    return verify(bank, 1, t.txn_ref, as_of=date(2026, 11, 28))  # type: ignore[arg-type]


def _min_balance(account_type: str) -> VerifiedFacts:
    t = txn(10, "FEE", "354.00", description=MIN_BALANCE_FEE)
    bank = FakeBank([customer(1, [account(10, account_type)])], [t])
    return verify(bank, 1, t.txn_ref, as_of=date(2026, 11, 28))  # type: ignore[arg-type]


def _retrieve(facts: VerifiedFacts | None, mistake: M, category: str, ml: FakeML | None = None, store=None,
              received: datetime = RECEIVED):
    store = store or FakeStore(CLAUSES, [c.id for c in CLAUSES])
    return retrieve("please refund this charge", category, mistake, store, ml or FakeML(),  # type: ignore[arg-type]
                    received, facts=facts)


def _card_facts(as_of: date) -> VerifiedFacts:
    return VerifiedFacts(verified=True, customer_id=1, mistake_type=M.CARD_DUPLICATE, as_of_date=as_of)


@pytest.mark.parametrize(("sanctioned_on", "clause", "other", "rule_words"), [
    (DAY_BEFORE, "RBC2025-327", "RBC2025-348-5", "unfair practice"),
    (FIRST_DAY, "RBC2025-348-5", "RBC2025-327", "Key Fact Statement"),
])
def test_loan_fee_clause_follows_the_sanction_date(sanctioned_on, clause, other, rule_words) -> None:
    facts = _loan_fee(sanctioned_on)
    assert facts.verified and facts.loan_sanctioned_on == sanctioned_on and rule_words in facts.rule
    found = _retrieve(facts, M.LOAN_UNDISCLOSED_FEE, "FAIR_PRACTICES_CODE")
    assert [c.id for c in found.clauses] == [clause] and other not in found.ids
    assert found.escalation and found.ids == [clause, "IOS2026-ESCALATION"]


def test_an_older_loan_reply_is_not_told_about_a_kfs() -> None:
    old = _loan_fee(DAY_BEFORE)
    assert "KFS" not in old.rule and "Key Fact" not in old.rule
    assert not any("KFS" in f.label for f in old.facts)


@pytest.mark.parametrize(("loan_type", "sanctioned_on"), [
    ("personal", None),          # no date from the bank
    (None, FIRST_DAY),           # unknown loan type
    ("corporate", FIRST_DAY),    # not a retail or MSME term loan
])
def test_kfs_paragraph_needs_a_known_retail_loan(loan_type, sanctioned_on) -> None:
    assert not cs.kfs_applies(loan_type, sanctioned_on)
    assert cs.clause_ids(M.LOAN_UNDISCLOSED_FEE, loan_type=loan_type,
                         loan_sanctioned_on=sanctioned_on) == ("RBC2025-327",)


@pytest.mark.parametrize(("account_type", "expected"), [
    ("savings", {"RBC2025-160-1", "RBC2025-160-2", "RBC2025-160-4"}),
    ("current", {"RBC2025-81-3", "RBC2025-81-7"}),  # para 160 is about savings accounts only
])
def test_min_balance_clauses_follow_the_account_type(account_type, expected) -> None:
    facts = _min_balance(account_type)
    assert facts.verified and facts.account_type == account_type
    found = _retrieve(facts, M.WRONG_MIN_BALANCE_CHARGE, "CHARGES")
    assert {c.id for c in found.clauses} == expected


# Received 28 Nov 2026, so the 30-day resolution deadline is 28 Dec.
@pytest.mark.parametrize(("as_of", "expected"), [
    (date(2026, 11, 28), {"RBC2025-63-2"}),                    # same day
    (date(2026, 12, 28), {"RBC2025-63-2"}),                    # the deadline day is on time
    (date(2026, 12, 29), {"RBC2025-63-2", "CARDS2025-85"}),    # breached
])
def test_cards_85_is_added_only_once_the_resolution_deadline_has_passed(as_of, expected) -> None:
    found = _retrieve(_card_facts(as_of), M.CARD_DUPLICATE, "ATM_DEBIT_CARD")
    assert {c.id for c in found.clauses} == expected
    assert found.allowed_rules == ["RBC_2025", "CARDS_2025", "IOS_2026"]
    assert not any(c.startswith("TAT2019") for c in found.ids)


def test_without_bank_facts_cards_85_is_not_assumed() -> None:
    assert [c.id for c in _retrieve(None, M.CARD_DUPLICATE, "ATM_DEBIT_CARD").clauses] == ["RBC2025-63-2"]


def test_the_resolution_deadline_length_comes_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("RBI_RESOLUTION_DAYS", "10")
    found = _retrieve(_card_facts(date(2026, 12, 9)), M.CARD_DUPLICATE, "ATM_DEBIT_CARD")
    assert "CARDS2025-85" in found.ids


def test_every_selected_clause_survives_when_ml_service_is_down() -> None:
    found = _retrieve(_min_balance("savings"), M.WRONG_MIN_BALANCE_CHARGE, "CHARGES",
                      FakeML(embed_ok=False, rerank_ok=False))
    assert {c.id for c in found.clauses} == set(cs.MIN_BALANCE_SAVINGS_CLAUSES)


def test_a_selected_clause_missing_from_the_index_is_reported() -> None:
    stale = FakeStore(tuple(c for c in CLAUSES if c.id != "CARDS2025-85"), [])
    found = _retrieve(_card_facts(date(2027, 1, 15)), M.CARD_DUPLICATE, "ATM_DEBIT_CARD", store=stale)
    assert [c.id for c in found.clauses] == ["RBC2025-63-2"]
    assert any("CARDS2025-85 is not in the index" in n for n in found.notes)


def test_upi_and_atm_are_still_left_to_search() -> None:
    assert cs.clause_ids(M.UPI_FAILED_NO_CREDIT) is None and cs.clause_ids(M.ATM_NOT_DISPENSED) is None
    found = _retrieve(None, M.UPI_FAILED_NO_CREDIT, "DIGITAL_BANKING")
    assert not any(c.rule in ("RBC_2025", "CARDS_2025") for c in found.clauses)


def test_selected_ids_exist_and_carry_no_date_a_draft_could_copy() -> None:
    by_id = {c.id: c for c in CLAUSES}
    for ids in (cs.CARD_DUPLICATE_CLAUSES, cs.CARD_OVERDUE_CLAUSES, cs.LOAN_KFS_CLAUSES, cs.LOAN_DISCLOSURE_CLAUSES,
                cs.MIN_BALANCE_SAVINGS_CLAUSES, cs.MIN_BALANCE_OTHER_CLAUSES):
        for cid in ids:
            clause = by_id[cid]
            assert clause.verbatim and not signals.find_dates(f"{clause.para} {clause.text}"), cid
