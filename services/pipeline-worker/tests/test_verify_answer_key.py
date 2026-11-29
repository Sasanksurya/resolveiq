"""Integration: Verify, through the live mock-bank API, must reproduce every row of
bank_eval.answer_key exactly (type, refund, compensation, delay days).

Needs `docker compose up -d` and a seeded mock bank. The admin DATABASE_URL is
used here, in the test only, to read the answer key; Verify itself only ever
sees the read-only bank API.
"""

from __future__ import annotations

import os
from collections import Counter
from datetime import date
from decimal import Decimal

import httpx
import pytest

from riq_pipeline.bank_client import BankClient
from riq_pipeline.config import load_env
from riq_pipeline.schemas import MistakeType
from riq_pipeline.verify import verify

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

pytestmark = pytest.mark.integration
AS_OF = "2026-11-28"  # the mock bank's fixed AS_OF_DATE


def _bank_url() -> str:
    return os.environ.get("MOCK_BANK_URL") or f"http://127.0.0.1:{os.environ.get('MOCK_BANK_PORT', '8001')}"


@pytest.fixture(scope="module")
def db():
    load_env()
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL not set")
    try:
        conn = psycopg.connect(url, row_factory=dict_row)
    except psycopg.OperationalError as exc:
        pytest.skip(f"database not reachable: {exc}")
    with conn:
        yield conn


@pytest.fixture(scope="module")
def bank():
    load_env()
    try:
        httpx.get(f"{_bank_url()}/health", timeout=3).raise_for_status()
    except httpx.HTTPError as exc:
        pytest.skip(f"mock bank not reachable: {exc}")
    with BankClient(_bank_url(), timeout_s=10) as client:
        yield client


@pytest.fixture(autouse=True)
def fixed_as_of(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIFY_AS_OF_DATE", AS_OF)


def _answer_key(db) -> list[dict]:
    return db.execute("SELECT * FROM bank_eval.answer_key ORDER BY id").fetchall()


def test_verify_reproduces_every_answer_key_row(db, bank) -> None:
    rows = _answer_key(db)
    assert len(rows) > 0
    mismatches, matched = [], Counter()
    for row in rows:
        kind = MistakeType(row["category"])
        # Only the ATM claim has to come from the customer; the other four are found from bank data.
        claimed = kind if kind is MistakeType.ATM_NOT_DISPENSED else None
        r = verify(bank, row["customer_id"], row["txn_ref"], claimed)
        got = (r.verified, r.mistake_type, r.txn_ref, r.related_txn_ref, r.txn_date, r.tat_days,
               r.as_of_date, r.delay_days, r.refund, r.compensation)
        want = (True, kind, row["txn_ref"], row["related_txn_ref"], row["txn_date"],
                row["tat_days"], row["as_of_date"], row["delay_days"], row["refund_amount"],
                row["compensation_amount"])
        if got == want and isinstance(r.refund, Decimal) and isinstance(r.compensation, Decimal):
            matched[kind] += 1
        else:
            mismatches.append((row["id"], row["txn_ref"], want, got, r.reasons))
    print(f"\nanswer key: {sum(matched.values())}/{len(rows)} rows matched exactly")
    for kind, n in sorted(matched.items()):
        print(f"  {kind:<26} {n}")
    assert not mismatches, mismatches[:5]


def test_test_customer_upi_case(db, bank) -> None:
    email = os.environ.get("TEST_CUSTOMER_EMAIL", "").strip()
    if not email:
        pytest.skip("TEST_CUSTOMER_EMAIL not set")
    row = db.execute(
        "SELECT k.* FROM bank_eval.answer_key k JOIN bank.customers c ON c.id = k.customer_id "
        "WHERE c.email = %s", (email,)).fetchone()
    assert row is not None, "test customer not in the answer key: re-seed the mock bank"

    for ref in (row["txn_ref"], None):  # with the ref, and found by scanning the account
        r = verify(bank, row["customer_id"], ref)
        assert r.verified and r.mistake_type is MistakeType.UPI_FAILED_NO_CREDIT
        assert r.txn_ref == row["txn_ref"]
        assert r.refund == Decimal("12000.00") == row["refund_amount"]
        assert r.compensation == row["compensation_amount"] == Decimal("700.00")
        assert (r.deadline, r.delay_days) == (date(2026, 11, 21), 7)
    print(f"\ntest customer: refund Rs {r.refund}, compensation Rs {r.compensation}, "
          f"deadline {r.deadline}, {r.delay_days} days late")


@pytest.mark.parametrize("where", [
    "t.channel = 'UPI' AND t.direction = 'debit' AND t.status = 'success'",
    "t.channel = 'ATM' AND t.status = 'success'",
    "t.channel = 'FEE' AND t.description = 'SMS alert charges'",
])
def test_transactions_that_are_fine_are_not_verified(db, bank, where: str) -> None:
    row = db.execute(
        "SELECT t.txn_ref, a.customer_id FROM bank.transactions t "
        "JOIN bank.accounts a ON a.id = t.account_id "
        "WHERE t.txn_ref NOT IN (SELECT txn_ref FROM bank_eval.answer_key) AND " + where +
        " ORDER BY t.id LIMIT 1").fetchone()
    r = verify(bank, row["customer_id"], row["txn_ref"])
    assert not r.verified and r.reasons
    assert r.refund == Decimal("0.00") and r.compensation == Decimal("0.00")


def test_no_genuine_card_purchase_is_flagged_as_duplicate(db, bank) -> None:
    """Every successful card debit that is not a planted duplicate (or its original) must not verify."""
    rows = db.execute(
        "SELECT t.txn_ref, a.customer_id FROM bank.transactions t "
        "JOIN bank.accounts a ON a.id = t.account_id "
        "WHERE t.channel = 'CARD' AND t.status = 'success' AND t.txn_ref NOT IN ("
        "  SELECT txn_ref FROM bank_eval.answer_key UNION "
        "  SELECT related_txn_ref FROM bank_eval.answer_key WHERE related_txn_ref IS NOT NULL) "
        "ORDER BY t.id LIMIT 200").fetchall()
    flagged = [r["txn_ref"] for r in rows if verify(bank, r["customer_id"], r["txn_ref"]).verified]
    assert not flagged
