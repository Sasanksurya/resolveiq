"""Tests for the planted mistakes, their answer key and the compensation maths."""

from collections import Counter
from datetime import date
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient

import plant
import seed
from tests.conftest import FAKE_CONTACT

D = Decimal


# ---------- compensation maths ----------


@pytest.mark.parametrize(
    ("txn_date", "tat", "as_of", "days", "amount"),
    [
        (date(2026, 11, 20), 1, date(2026, 11, 21), 0, "0.00"),    # UPI reversed on T+1: on time
        (date(2026, 11, 20), 1, date(2026, 11, 22), 1, "100.00"),  # one day late
        (date(2026, 11, 20), 1, date(2026, 11, 20), 0, "0.00"),    # same day
        (date(2026, 11, 10), 5, date(2026, 11, 15), 0, "0.00"),    # ATM reversed on T+5: on time
        (date(2026, 11, 10), 5, date(2026, 11, 16), 1, "100.00"),
        (date(2026, 11, 10), 5, date(2026, 11, 28), 13, "1300.00"),
        (date(2026, 2, 27), 1, date(2026, 3, 3), 3, "300.00"),     # across a short February
        (date(2025, 12, 30), 5, date(2026, 1, 9), 5, "500.00"),    # across a year end
    ],
)
def test_compensation_is_rs_100_per_day_after_tat(
    txn_date: date, tat: int, as_of: date, days: int, amount: str
) -> None:
    assert plant.delay_days(txn_date, tat, as_of) == days
    assert plant.compensation(txn_date, tat, as_of) == D(amount)


def test_no_compensation_without_tat() -> None:
    assert plant.compensation(date(2025, 12, 1), None) == D("0.00")


# ---------- answer key contents ----------


def test_planting_is_deterministic(data: seed.BankData, planted: plant.Planted) -> None:
    assert plant.plant(data, FAKE_CONTACT) == planted


def test_base_rows_are_untouched(data: seed.BankData, planted: plant.Planted) -> None:
    assert planted.data.transactions[: len(data.transactions)] == data.transactions
    assert planted.data.customers[: len(data.customers)] == data.customers
    assert planted.data.accounts[: len(data.accounts)] == data.accounts


def test_every_mistake_type_planted_30_to_50_times(planted: plant.Planted) -> None:
    counts = Counter(row.category for row in planted.answer_key)
    assert set(counts) == set(plant.CATEGORIES)
    assert all(30 <= n <= 50 for n in counts.values()), counts


def test_answer_key_points_at_real_transactions(planted: plant.Planted) -> None:
    txns = {t.txn_ref: t for t in planted.data.transactions}
    owner = {a.id: a.customer_id for a in planted.data.accounts}
    refs = [row.txn_ref for row in planted.answer_key]
    assert len(set(refs)) == len(refs)
    for row in planted.answer_key:
        t = txns[row.txn_ref]
        assert (t.account_id, owner[t.account_id]) == (row.account_id, row.customer_id)
        assert t.created_at.date() == row.txn_date
        assert seed.WINDOW_START <= t.created_at <= seed.WINDOW_END


def test_planted_rows_look_like_their_mistake(planted: plant.Planted) -> None:
    txns = {t.txn_ref: t for t in planted.data.transactions}
    accounts = {a.id: a for a in planted.data.accounts}
    loan_numbers = {loan.loan_number for loan in planted.data.loans}
    for row in planted.answer_key:
        t = txns[row.txn_ref]
        assert t.direction == "debit"
        if row.category == plant.UPI_FAILED:
            assert (t.channel, t.status) == ("UPI", "pending")
        elif row.category == plant.ATM_NOT_DISPENSED:
            assert (t.channel, t.status) == ("ATM", "success")
        elif row.category == plant.CARD_DUPLICATE:
            original = txns[row.related_txn_ref]
            assert t.channel == original.channel == "CARD"
            assert (t.account_id, t.amount, t.counterparty) == (
                original.account_id, original.amount, original.counterparty)
            assert 60 <= (t.created_at - original.created_at).total_seconds() <= 300
        elif row.category == plant.LOAN_UNDISCLOSED_FEE:
            assert t.channel == "FEE" and t.counterparty.removeprefix("Loan ") in loan_numbers
        else:
            account = accounts[t.account_id]
            assert t.description == seed.MIN_BALANCE_FEE
            assert account.balance >= seed.MIN_BALANCE[account.account_type]


def test_refund_and_compensation_per_row(planted: plant.Planted) -> None:
    txns = {t.txn_ref: t for t in planted.data.transactions}
    for row in planted.answer_key:
        assert row.refund_amount == txns[row.txn_ref].amount
        assert row.as_of_date == plant.AS_OF_DATE
        if row.category in (plant.UPI_FAILED, plant.ATM_NOT_DISPENSED):
            tat = 1 if row.category == plant.UPI_FAILED else 5
            expected_days = (plant.AS_OF_DATE - row.txn_date).days - tat
            assert row.tat_days == tat
            assert row.delay_days == expected_days >= 1  # every planted case is already overdue
            assert (plant.AS_OF_DATE - row.txn_date).days <= plant.PENDING_WINDOW_DAYS
            assert row.delay_days <= plant.PENDING_WINDOW_DAYS - tat
            assert row.compensation_amount == D(100) * expected_days
        else:
            assert row.tat_days is None
            assert (row.delay_days, row.compensation_amount) == (0, D("0.00"))


def test_test_customer_failed_upi(planted: plant.Planted) -> None:
    customer = next(c for c in planted.data.customers if c.id == planted.test_customer_id)
    assert (customer.email, customer.phone) == (FAKE_CONTACT.email, FAKE_CONTACT.phone)
    [row] = [r for r in planted.answer_key if r.customer_id == customer.id]
    txn = next(t for t in planted.data.transactions if t.txn_ref == row.txn_ref)
    assert (txn.channel, txn.direction, txn.status, txn.amount) == ("UPI", "debit", "pending", D("12000.00"))
    assert row.category == plant.UPI_FAILED
    assert row.txn_date == date(2026, 11, 20)
    assert row.delay_days == 7  # deadline T+1 = 21 Nov; 22..28 Nov are late
    assert (row.refund_amount, row.compensation_amount) == (D("12000.00"), D("700.00"))


def test_filler_has_no_look_alikes(data: seed.BankData) -> None:
    accounts = {a.id: a for a in data.accounts}
    assert not [t for t in data.transactions if t.channel == "UPI" and t.status == "pending"]
    for t in data.transactions:
        if t.description == seed.MIN_BALANCE_FEE:
            account = accounts[t.account_id]
            assert account.balance < seed.MIN_BALANCE[account.account_type]


# ---------- database ----------


def test_answer_key_counts_in_db(database_url: str, seeded_schema: str, planted: plant.Planted) -> None:
    with psycopg.connect(database_url) as conn:
        report = seed.answer_key_report(conn, seeded_schema)
    expected = Counter(row.category for row in planted.answer_key)
    assert {category: count for category, count, _, _ in report} == expected
    comp = {category: total for category, _, _, total in report}
    assert comp[plant.UPI_FAILED] == sum(
        r.compensation_amount for r in planted.answer_key if r.category == plant.UPI_FAILED)


def test_api_connection_cannot_see_answer_key(client: TestClient) -> None:
    # The API's search_path is the bank schema only. (A fully qualified query by the
    # same DB user could still reach it; real isolation needs a separate DB role.)
    with client.app.state.pool.connection() as conn:
        with pytest.raises(psycopg.errors.UndefinedTable):
            conn.execute("SELECT 1 FROM answer_key")
