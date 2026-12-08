"""Pydantic models: what the mock bank returns, and what Verify returns.

Money is always Decimal (the bank sends it as a string), never float.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ZERO = Decimal("0.00")


# ---------- mock bank responses (read-only) ----------


class _BankModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class Account(_BankModel):
    id: int
    account_number: str
    account_type: Literal["savings", "current"]
    balance: Decimal


class Loan(_BankModel):
    id: int
    loan_number: str
    account_id: int
    status: Literal["active", "closed"]
    loan_type: str | None = None      # home / personal / vehicle at the mock bank
    start_date: date | None = None    # stands in for the sanction date


class Customer(_BankModel):
    id: int
    accounts: list[Account]
    loans: list[Loan]

    def account(self, account_id: int) -> Account | None:
        return next((a for a in self.accounts if a.id == account_id), None)


class Transaction(_BankModel):
    id: int
    txn_ref: str
    account_id: int
    loan_id: int | None
    channel: Literal["UPI", "ATM", "CARD", "LOAN_EMI", "FEE"]
    direction: Literal["debit", "credit"]
    amount: Decimal
    status: Literal["success", "failed", "pending", "reversed"]
    counterparty: str
    description: str
    created_at: datetime


class TransactionPage(_BankModel):
    account_id: int
    total: int
    limit: int
    offset: int
    items: list[Transaction]


# ---------- Verify output ----------


class MistakeType(StrEnum):
    UPI_FAILED_NO_CREDIT = "UPI_FAILED_NO_CREDIT"
    ATM_NOT_DISPENSED = "ATM_NOT_DISPENSED"
    CARD_DUPLICATE = "CARD_DUPLICATE"
    LOAN_UNDISCLOSED_FEE = "LOAN_UNDISCLOSED_FEE"
    WRONG_MIN_BALANCE_CHARGE = "WRONG_MIN_BALANCE_CHARGE"


class Fact(BaseModel):
    """One thing read from the bank, in words an analyst can check."""

    label: str
    value: str


class VerifiedFacts(BaseModel):
    """Result of Verify. Every amount and date here is computed by code, not an LLM.

    verified=False means the bank data does not support a bank mistake (or Verify
    could not tell); `reasons` says why and the case goes to a human.
    """

    verified: bool
    customer_id: int
    mistake_type: MistakeType | None = None
    txn_ref: str | None = None
    related_txn_ref: str | None = None
    txn_date: date | None = None
    as_of_date: date
    # Read from the bank so clause_selection can pick the right RBI paragraph
    account_type: str | None = None            # minimum-balance cases
    loan_type: str | None = None               # loan-fee cases
    loan_sanctioned_on: date | None = None     # loan-fee cases
    tat_days: int | None = None
    deadline: date | None = None
    delay_days: int = 0
    refund: Decimal = ZERO
    compensation: Decimal = ZERO
    needs_analyst_check: bool = False
    facts: list[Fact] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    rule: str | None = None
