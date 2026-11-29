"""Pydantic response models. Money is Decimal (serialised as a string, no float rounding)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

Channel = Literal["UPI", "ATM", "CARD", "LOAN_EMI", "FEE"]


class Account(BaseModel):
    id: int
    account_number: str
    ifsc: str
    account_type: Literal["savings", "current"]
    balance: Decimal
    opened_at: datetime


class Loan(BaseModel):
    id: int
    loan_number: str
    account_id: int
    loan_type: Literal["home", "personal", "vehicle"]
    principal: Decimal
    interest_rate: Decimal
    tenure_months: int
    emi_amount: Decimal
    start_date: date
    status: Literal["active", "closed"]


class Customer(BaseModel):
    id: int
    full_name: str
    email: str
    phone: str
    pan: str
    city: str
    state: str
    created_at: datetime
    accounts: list[Account]
    loans: list[Loan]


class Transaction(BaseModel):
    id: int
    txn_ref: str
    account_id: int
    loan_id: int | None
    channel: Channel
    direction: Literal["debit", "credit"]
    amount: Decimal
    status: Literal["success", "failed", "pending", "reversed"]
    counterparty: str
    description: str
    created_at: datetime


class TransactionPage(BaseModel):
    account_id: int
    total: int
    limit: int
    offset: int
    items: list[Transaction]


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    db: Literal["ok", "down"]
