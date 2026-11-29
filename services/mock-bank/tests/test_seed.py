"""Pure-Python tests of the generator and its money/date maths (no database needed)."""

import re
from collections import Counter
from datetime import date
from decimal import Decimal

import pytest

import seed


def test_generate_is_deterministic(data: seed.BankData) -> None:
    assert seed.generate() == data


def test_row_counts(data: seed.BankData) -> None:
    assert len(data.customers) == 200
    assert len(data.transactions) == 5_000
    assert len(data.loans) == 60
    assert 200 <= len(data.accounts) <= 400


def test_all_channels_present(data: seed.BankData) -> None:
    channels = Counter(t.channel for t in data.transactions)
    assert set(channels) == {"UPI", "ATM", "CARD", "LOAN_EMI", "FEE"}
    assert channels.most_common(1)[0][0] == "UPI"


def test_amounts_are_positive_paise(data: seed.BankData) -> None:
    for t in data.transactions:
        assert t.amount > 0
        assert t.amount == t.amount.quantize(Decimal("0.01"))


def test_transactions_inside_window(data: seed.BankData) -> None:
    assert all(seed.WINDOW_START <= t.created_at <= seed.WINDOW_END for t in data.transactions)


def test_refs_unique_and_prefixed(data: seed.BankData) -> None:
    refs = [t.txn_ref for t in data.transactions]
    assert len(set(refs)) == len(refs)
    for t in data.transactions:
        assert re.fullmatch(seed._TxnFactory.PREFIX[t.channel] + r"\d{12}", t.txn_ref)


def test_emi_transactions_match_their_loan(data: seed.BankData) -> None:
    loans = {loan.id: loan for loan in data.loans}
    emis = [t for t in data.transactions if t.channel == "LOAN_EMI"]
    assert emis
    for t in emis:
        loan = loans[t.loan_id]
        assert t.amount == loan.emi_amount
        assert t.account_id == loan.account_id
    assert all(t.loan_id is None for t in data.transactions if t.channel != "LOAN_EMI")


def test_customer_identifiers_look_indian(data: seed.BankData) -> None:
    for c in data.customers:
        assert re.fullmatch(r"\+91[6-9]\d{9}", c.phone)
        assert re.fullmatch(r"[A-Z]{3}P[A-Z]\d{4}[A-Z]", c.pan)
        assert c.email.endswith("@example.com")


@pytest.mark.parametrize(
    ("principal", "rate", "months", "expected"),
    [
        # Expected values cross-checked with an independent float calculation.
        ("100000", "12", 12, "8884.88"),
        ("500000", "10.5", 60, "10746.95"),
        ("2500000", "8.5", 240, "21695.58"),
    ],
)
def test_emi_formula(principal: str, rate: str, months: int, expected: str) -> None:
    assert seed.emi(Decimal(principal), Decimal(rate), months) == Decimal(expected)


def test_add_months_rolls_over_year() -> None:
    assert seed.add_months(date(2025, 11, 28), 3) == date(2026, 2, 28)
    assert seed.add_months(date(2026, 3, 15), -4) == date(2025, 11, 15)
