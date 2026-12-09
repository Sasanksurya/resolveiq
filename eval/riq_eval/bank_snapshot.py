"""Read what the golden-set builder needs from the seeded mock bank.

Uses the admin DATABASE_URL because it reads bank_eval.answer_key, which the
pipeline under test can never see. Only the builder (and its check) call this.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Customer:
    id: int
    full_name: str
    email: str
    phone: str
    pan: str
    city: str


@dataclass(frozen=True)
class Account:
    id: int
    customer_id: int
    account_number: str
    ifsc: str
    account_type: str


@dataclass(frozen=True)
class Loan:
    loan_number: str
    loan_type: str
    start_date: date


@dataclass(frozen=True)
class Txn:
    txn_ref: str
    account_id: int
    customer_id: int
    channel: str
    direction: str
    amount: Decimal
    status: str
    counterparty: str
    description: str
    created_at: datetime


@dataclass(frozen=True)
class KeyRow:
    id: int
    txn_ref: str
    customer_id: int
    category: str
    txn_date: date
    delay_days: int
    refund: Decimal
    compensation: Decimal


@dataclass(frozen=True)
class BankSnapshot:
    customers: dict[int, Customer]
    accounts: dict[int, Account]
    txns: dict[str, Txn]
    answer_key: list[KeyRow]
    loans: dict[str, Loan]  # by loan number

    def account_of(self, customer_id: int) -> Account:
        return min((a for a in self.accounts.values() if a.customer_id == customer_id), key=lambda a: a.id)


def database_url() -> str:
    load_dotenv(REPO_ROOT / ".env")
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("DATABASE_URL (admin) is not set in .env")
    return url


def load_snapshot(url: str | None = None, bank_schema: str = "bank", eval_schema: str = "bank_eval") -> BankSnapshot:
    import psycopg

    with psycopg.connect(url or database_url()) as conn, conn.cursor() as cur:
        cur.execute(f"SELECT id, full_name, email, phone, pan, city FROM {bank_schema}.customers")
        customers = {r[0]: Customer(*r) for r in cur.fetchall()}
        cur.execute(f"SELECT id, customer_id, account_number, ifsc, account_type FROM {bank_schema}.accounts")
        accounts = {r[0]: Account(*r) for r in cur.fetchall()}
        cur.execute(
            f"SELECT t.txn_ref, t.account_id, a.customer_id, t.channel, t.direction, t.amount, t.status,"
            f" t.counterparty, t.description, t.created_at"
            f" FROM {bank_schema}.transactions t JOIN {bank_schema}.accounts a ON a.id = t.account_id")
        txns = {r[0]: Txn(*r) for r in cur.fetchall()}
        cur.execute(
            f"SELECT id, txn_ref, customer_id, category, txn_date, delay_days, refund_amount,"
            f" compensation_amount FROM {eval_schema}.answer_key ORDER BY id")
        key = [KeyRow(*r) for r in cur.fetchall()]
        cur.execute(f"SELECT loan_number, loan_type, start_date FROM {bank_schema}.loans")
        loans = {r[0]: Loan(*r) for r in cur.fetchall()}
    return BankSnapshot(customers, accounts, txns, key, loans)
