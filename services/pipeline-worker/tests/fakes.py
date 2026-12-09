"""An in-memory stand-in for BankClient, plus builders for test data."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from itertools import count

from riq_pipeline.bank_client import BankNotFound
from riq_pipeline.money import IST
from riq_pipeline.schemas import Account, Customer, Loan, Transaction

_ids = count(1)


def account(id: int, account_type: str = "savings", balance: str = "50000.00") -> Account:
    return Account(id=id, account_number=f"{id:012d}", account_type=account_type,
                   balance=Decimal(balance))


def loan(id: int, account_id: int, loan_number: str, start_date: date | None = None,
         loan_type: str | None = "personal") -> Loan:
    return Loan(id=id, loan_number=loan_number, account_id=account_id, status="active",
                loan_type=loan_type, start_date=start_date)


def customer(id: int, accounts: list[Account], loans: list[Loan] | None = None) -> Customer:
    return Customer(id=id, accounts=accounts, loans=loans or [])


def txn(account_id: int, channel: str, amount: str, status: str = "success",
        at: datetime = datetime(2026, 11, 20, 14, 5, tzinfo=IST), direction: str = "debit",
        counterparty: str = "someone", description: str = "", ref: str | None = None) -> Transaction:
    n = next(_ids)
    return Transaction(id=n, txn_ref=ref or f"T{n:06d}", account_id=account_id, loan_id=None,
                       channel=channel, direction=direction, amount=Decimal(amount), status=status,
                       counterparty=counterparty, description=description or f"{channel} txn",
                       created_at=at)


class FakeBank:
    """Duck-types BankClient. Records nothing and never writes, like the real one."""

    def __init__(self, customers: list[Customer], transactions: list[Transaction]) -> None:
        self.customers = {c.id: c for c in customers}
        self.transactions = transactions

    def get_customer(self, customer_id: int) -> Customer:
        if customer_id not in self.customers:
            raise BankNotFound(f"customer {customer_id}")
        return self.customers[customer_id]

    def get_transaction(self, txn_ref: str) -> Transaction:
        for t in self.transactions:
            if t.txn_ref == txn_ref:
                return t
        raise BankNotFound(txn_ref)

    def iter_transactions(self, account_id: int) -> Iterator[Transaction]:
        rows = [t for t in self.transactions if t.account_id == account_id]
        yield from sorted(rows, key=lambda t: (t.created_at, t.id), reverse=True)
