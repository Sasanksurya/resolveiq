"""Verify against a fake bank: each mistake type, and the cases that must NOT verify."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from riq_pipeline.bank_client import BankUnavailable
from riq_pipeline.money import IST
from riq_pipeline.schemas import MistakeType as M
from riq_pipeline.verify import MIN_BALANCE_FEE, verify

from tests.fakes import FakeBank, account, customer, loan, txn

AS_OF = date(2026, 11, 28)
T0 = datetime(2026, 11, 20, 14, 5, tzinfo=IST)


def run(bank: FakeBank, ref: str | None = None, claimed: M | None = None, cid: int = 1):
    return verify(bank, cid, ref, claimed, as_of=AS_OF)  # type: ignore[arg-type]


def one_account_bank(*txns, acct=None, loans=None) -> FakeBank:
    return FakeBank([customer(1, [acct or account(10)], loans)], list(txns))


# ---------- UPI ----------


def test_upi_pending_past_deadline_gets_refund_and_compensation() -> None:
    t = txn(10, "UPI", "12000.00", status="pending", at=T0)
    r = run(one_account_bank(t), t.txn_ref)
    assert r.verified and r.mistake_type is M.UPI_FAILED_NO_CREDIT
    assert (r.refund, r.compensation, r.delay_days) == (Decimal("12000.00"), Decimal("700.00"), 7)
    assert (r.txn_date, r.deadline, r.tat_days) == (date(2026, 11, 20), date(2026, 11, 21), 1)
    assert not r.needs_analyst_check and r.rule and "T+1" in r.rule


def test_upi_pending_within_deadline_owes_refund_but_no_compensation() -> None:
    t = txn(10, "UPI", "500.00", status="pending", at=datetime(2026, 11, 27, 22, 0, tzinfo=IST))
    r = run(one_account_bank(t), t.txn_ref)
    assert r.verified and r.compensation == Decimal("0.00") and r.delay_days == 0
    assert r.deadline == date(2026, 11, 28)


@pytest.mark.parametrize(("status", "words"), [
    ("success", "successful"), ("failed", "no money left"), ("reversed", "already reversed"),
])
def test_upi_that_is_fine_is_not_verified(status: str, words: str) -> None:
    t = txn(10, "UPI", "900.00", status=status)
    r = run(one_account_bank(t), t.txn_ref)
    assert not r.verified and r.mistake_type is None
    assert r.refund == Decimal("0.00") and r.compensation == Decimal("0.00")
    assert words in r.reasons[0]


def test_upi_credit_is_not_verified() -> None:
    t = txn(10, "UPI", "900.00", status="pending", direction="credit")
    assert not run(one_account_bank(t), t.txn_ref).verified


# ---------- ATM ----------


def test_atm_without_claim_is_not_verified() -> None:
    t = txn(10, "ATM", "5000.00", at=datetime(2026, 11, 1, 10, 0, tzinfo=IST))
    r = run(one_account_bank(t), t.txn_ref)
    assert not r.verified and "cannot show whether cash came out" in r.reasons[0]


def test_atm_with_claim_is_verified_but_flagged_for_analyst() -> None:
    t = txn(10, "ATM", "5000.00", at=datetime(2026, 11, 1, 10, 0, tzinfo=IST))
    r = run(one_account_bank(t), t.txn_ref, M.ATM_NOT_DISPENSED)
    assert r.verified and r.mistake_type is M.ATM_NOT_DISPENSED and r.needs_analyst_check
    # T = 1 Nov, due 6 Nov, 22 days late on 28 Nov.
    assert (r.deadline, r.delay_days, r.compensation) == (date(2026, 11, 6), 22, Decimal("2200.00"))
    assert r.refund == Decimal("5000.00")


@pytest.mark.parametrize("status", ["failed", "reversed"])
def test_atm_failed_or_reversed_is_not_verified_even_with_claim(status: str) -> None:
    t = txn(10, "ATM", "5000.00", status=status)
    assert not run(one_account_bank(t), t.txn_ref, M.ATM_NOT_DISPENSED).verified


# ---------- card duplicate ----------


def _card_pair(gap: timedelta = timedelta(seconds=120), second_amount: str = "1499.00"):
    first = txn(10, "CARD", "1499.00", at=T0, counterparty="Acme Ltd")
    second = txn(10, "CARD", second_amount, at=T0 + gap, counterparty="Acme Ltd")
    return first, second


def test_card_duplicate_given_the_later_charge() -> None:
    first, second = _card_pair()
    r = run(one_account_bank(first, second), second.txn_ref)
    assert r.verified and r.mistake_type is M.CARD_DUPLICATE
    assert (r.txn_ref, r.related_txn_ref) == (second.txn_ref, first.txn_ref)
    assert r.refund == Decimal("1499.00") and r.compensation == Decimal("0.00")
    assert r.deadline is None and r.delay_days == 0


def test_card_duplicate_given_the_original_charge_still_refunds_the_later_one() -> None:
    first, second = _card_pair()
    r = run(one_account_bank(first, second), first.txn_ref)
    assert r.verified and (r.txn_ref, r.related_txn_ref) == (second.txn_ref, first.txn_ref)


@pytest.mark.parametrize("pair_kwargs", [
    {"gap": timedelta(minutes=20)},       # too far apart: two real purchases
    {"second_amount": "1500.00"},         # different amount
])
def test_card_charges_that_are_not_duplicates(pair_kwargs: dict) -> None:
    first, second = _card_pair(**pair_kwargs)
    r = run(one_account_bank(first, second), second.txn_ref)
    assert not r.verified and "genuine purchase" in r.reasons[0]


def test_single_card_purchase_is_not_verified() -> None:
    t = txn(10, "CARD", "250.00", counterparty="Shop")
    assert not run(one_account_bank(t), t.txn_ref).verified


# ---------- minimum balance ----------


def test_min_balance_charge_on_funded_account_is_refunded() -> None:
    t = txn(10, "FEE", "354.00", description=MIN_BALANCE_FEE, counterparty="Bank charges")
    r = run(one_account_bank(t, acct=account(10, "savings", "5000.00")), t.txn_ref)  # exactly at minimum
    assert r.verified and r.mistake_type is M.WRONG_MIN_BALANCE_CHARGE
    assert r.refund == Decimal("354.00") and r.compensation == Decimal("0.00")


def test_min_balance_charge_on_low_account_is_correct() -> None:
    t = txn(10, "FEE", "354.00", description=MIN_BALANCE_FEE)
    r = run(one_account_bank(t, acct=account(10, "current", "9999.99")), t.txn_ref)
    assert not r.verified and "below the minimum" in r.reasons[0]


# ---------- loan fee ----------


def test_undisclosed_loan_fee_is_refunded() -> None:
    t = txn(10, "FEE", "2500.00", description="Loan documentation charges - LN1")
    r = run(one_account_bank(t, loans=[loan(5, 10, "LN1")]), t.txn_ref)
    assert r.verified and r.mistake_type is M.LOAN_UNDISCLOSED_FEE and r.refund == Decimal("2500.00")


def test_disclosed_loan_fee_is_not_verified() -> None:
    t = txn(10, "FEE", "2500.00", description="Loan processing fee - LN1")
    r = run(one_account_bank(t, loans=[loan(5, 10, "LN1")]), t.txn_ref)
    assert not r.verified and "disclosed" in r.reasons[0]


def test_fee_naming_someone_elses_loan_is_not_verified() -> None:
    t = txn(10, "FEE", "2500.00", description="Loan documentation charges - LN999")
    assert not run(one_account_bank(t, loans=[loan(5, 10, "LN1")]), t.txn_ref).verified


def test_ordinary_fee_is_not_verified() -> None:
    t = txn(10, "FEE", "20.00", description="SMS alert charges")
    r = run(one_account_bank(t), t.txn_ref)
    assert not r.verified and "not one of the mistake types" in r.reasons[0]


# ---------- ownership, lookups and errors ----------


def test_transaction_on_another_customers_account_is_refused() -> None:
    t = txn(20, "UPI", "100.00", status="pending")
    bank = FakeBank([customer(1, [account(10)]), customer(2, [account(20)])], [t])
    r = run(bank, t.txn_ref, cid=1)
    assert not r.verified and "not on any of this customer's accounts" in r.reasons[0]


def test_unknown_customer_and_unknown_txn() -> None:
    bank = one_account_bank()
    assert "Customer not found" in run(bank, cid=99).reasons[0]
    assert "not found" in run(bank, "NOPE").reasons[0]


def test_bank_outage_is_raised_for_the_caller_to_handle() -> None:
    class DownBank(FakeBank):
        def get_customer(self, customer_id: int):
            raise BankUnavailable("down")

    with pytest.raises(BankUnavailable):
        run(DownBank([], []))


def test_claim_that_disagrees_with_bank_data_is_flagged() -> None:
    t = txn(10, "UPI", "100.00", status="pending")
    r = run(one_account_bank(t), t.txn_ref, M.CARD_DUPLICATE)
    assert r.verified and r.mistake_type is M.UPI_FAILED_NO_CREDIT and r.needs_analyst_check


# ---------- no txn ref: scan the customer's accounts ----------


def test_scan_finds_the_single_mistake() -> None:
    bad = txn(10, "UPI", "12000.00", status="pending", at=T0)
    fine = txn(10, "UPI", "50.00")
    r = run(one_account_bank(bad, fine))
    assert r.verified and r.txn_ref == bad.txn_ref and r.compensation == Decimal("700.00")


def test_scan_counts_a_card_pair_once() -> None:
    first, second = _card_pair()
    r = run(one_account_bank(first, second))
    assert r.verified and r.txn_ref == second.txn_ref


def test_scan_with_nothing_wrong_is_not_verified() -> None:
    r = run(one_account_bank(txn(10, "UPI", "50.00"), txn(10, "ATM", "500.00")))
    assert not r.verified and "No transaction" in r.reasons[0]


def test_scan_with_two_candidates_asks_an_analyst() -> None:
    a = txn(10, "UPI", "100.00", status="pending")
    b = txn(10, "FEE", "300.00", description=MIN_BALANCE_FEE)
    r = run(one_account_bank(a, b))
    assert not r.verified and a.txn_ref in r.reasons[0] and b.txn_ref in r.reasons[0]


def test_scan_uses_the_claim_to_pick_between_candidates() -> None:
    a = txn(10, "UPI", "100.00", status="pending")
    b = txn(10, "FEE", "300.00", description=MIN_BALANCE_FEE)
    r = run(one_account_bank(a, b), claimed=M.WRONG_MIN_BALANCE_CHARGE)
    assert r.verified and r.txn_ref == b.txn_ref


def test_scan_cannot_verify_an_atm_claim_without_a_ref() -> None:
    r = run(one_account_bank(txn(10, "ATM", "500.00")), claimed=M.ATM_NOT_DISPENSED)
    assert not r.verified and "needs the transaction ref" in r.reasons[0]


def test_counterparty_upi_ids_from_the_bank_are_redacted_in_facts() -> None:
    """Facts are stored and audited; a P2P counterparty's UPI ID is someone else's personal data."""
    t = txn(10, "UPI", "900.00", status="pending", description="UPI paid to ramesh72@oksbi")
    r = run(one_account_bank(t), t.txn_ref)
    text = " ".join(f.value for f in r.facts) + " ".join(r.reasons)
    assert r.verified and "ramesh72@oksbi" not in text and "<UPI_ID_1>" in text
    unverified = run(one_account_bank(txn(10, "UPI", "900.00", description="UPI paid to ramesh72@oksbi")),
                     None)
    assert "ramesh72@oksbi" not in " ".join(f.value for f in unverified.facts) + " ".join(unverified.reasons)
