"""All refund, compensation and deadline maths. Decimal only, dates in IST.

Rules (RBI circular on harmonised TAT, 20 Sept 2019; see data/rbi/sources.md):
  * T is the transaction date in IST; days are calendar days.
  * Failed UPI, account debited but beneficiary not credited: reverse by T+1.
  * ATM, account debited but cash not dispensed: reverse by T+5.
  * After that deadline: Rs 100 for every day of delay.
  * Card duplicate, undisclosed loan fee and wrong minimum-balance charge:
    refund only, no per-day compensation.

Separately, the bank has RBI_RESOLUTION_DAYS (30) from receiving a complaint to
resolve it. That clock applies to every complaint type and decides no money here.

A reversal on the deadline day itself is on time. While the refund is still
pending, the delay runs up to the "as of" date (VERIFY_AS_OF_DATE, else today in IST).

The LLM never does any of this; it is given the results and must copy them.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from riq_pipeline.config import load_env
from riq_pipeline.schemas import MistakeType

IST = timezone(timedelta(hours=5, minutes=30), "IST")  # India has no daylight saving
PAISE = Decimal("0.01")
COMPENSATION_PER_DAY = Decimal("100.00")

TAT_DAYS: dict[MistakeType, int | None] = {
    MistakeType.UPI_FAILED_NO_CREDIT: 1,
    MistakeType.ATM_NOT_DISPENSED: 5,
    MistakeType.CARD_DUPLICATE: None,
    MistakeType.LOAN_UNDISCLOSED_FEE: None,
    MistakeType.WRONG_MIN_BALANCE_CHARGE: None,
}


def to_money(value: Decimal | int | str) -> Decimal:
    """Round to paise. Floats are refused: they cannot hold money exactly."""
    if isinstance(value, float):
        raise TypeError("money must be Decimal, int or str, never float")
    return Decimal(value).quantize(PAISE, rounding=ROUND_HALF_UP)


def txn_date_ist(created_at: datetime) -> date:
    """The calendar date of a timestamp in India. Naive timestamps are refused."""
    if created_at.tzinfo is None:
        raise ValueError("created_at must be timezone-aware")
    return created_at.astimezone(IST).date()


def today_ist(now: datetime | None = None) -> date:
    return (now or datetime.now(IST)).astimezone(IST).date()


def as_of_date(now: datetime | None = None) -> date:
    """VERIFY_AS_OF_DATE (YYYY-MM-DD) when set, so tests match the mock bank; else today in IST."""
    load_env()
    fixed = os.environ.get("VERIFY_AS_OF_DATE", "").strip()
    return date.fromisoformat(fixed) if fixed else today_ist(now)


def deadline(txn_date: date, tat_days: int) -> date:
    """Last day by which the bank must reverse the debit (T + TAT)."""
    return txn_date + timedelta(days=tat_days)


def delay_days(txn_date: date, tat_days: int, as_of: date) -> int:
    """Whole days past the deadline. 0 on or before the deadline day."""
    return max(0, (as_of - deadline(txn_date, tat_days)).days)


def compensation(txn_date: date, tat_days: int | None, as_of: date) -> Decimal:
    """Rs 100 per day of delay for TAT-bound failures; Rs 0 when no TAT applies."""
    if tat_days is None:
        return to_money(0)
    return to_money(COMPENSATION_PER_DAY * delay_days(txn_date, tat_days, as_of))


def refund(amount: Decimal) -> Decimal:
    """The full wrongly-debited amount, to the paisa."""
    if amount <= 0:
        raise ValueError("refund amount must be positive")
    return to_money(amount)


DEFAULT_RESOLUTION_DAYS = 30


def resolution_deadline(received: date, days: int | None = None) -> date:
    """Last day to resolve a complaint received on `received` (RBI_RESOLUTION_DAYS later)."""
    if days is None:
        load_env()
        days = int(os.environ.get("RBI_RESOLUTION_DAYS") or DEFAULT_RESOLUTION_DAYS)
    return received + timedelta(days=days)


def resolution_overdue(received: date, as_of: date, days: int | None = None) -> bool:
    """True once the complaint's resolution deadline has passed. The deadline day is on time."""
    return as_of > resolution_deadline(received, days)


DEFAULT_CREDIT_DAYS = 1


def credit_by(as_of: date, days: int | None = None) -> date:
    """The date the reply promises the refund and compensation by (as_of + REFUND_CREDIT_DAYS).

    A bank policy choice, not an RBI rule. Computed here so the LLM only copies it.
    """
    if days is None:
        load_env()
        days = int(os.environ.get("REFUND_CREDIT_DAYS") or DEFAULT_CREDIT_DAYS)
    if days < 0:
        raise ValueError("REFUND_CREDIT_DAYS must be 0 or more")
    return as_of + timedelta(days=days)
