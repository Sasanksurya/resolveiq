"""Who may close a case: maker-checker, the escalation chain and stalled runs. Pure code.

* Maker-checker: a reply that involves more than MAKER_CHECKER_LIMIT rupees (default
  10000, strictly more) needs a second person. The maker proposes, a manager who is
  not the maker approves or returns it.
* Escalation: L1 -> L2 -> Nodal Officer -> Principal Nodal Officer, one step at a time.
* Timeout: a case still received/processing PIPELINE_STALL_MINUTES after its last
  change is "stalled" and a person may take it over. Nothing is changed automatically.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from riq_pipeline import signals

LEVELS = {1: "L1", 2: "L2", 3: "Nodal Officer", 4: "Principal Nodal Officer"}
TOP_LEVEL = max(LEVELS)
RUNNING = {"received", "processing"}


def checker_limit() -> Decimal:
    return Decimal(os.environ.get("MAKER_CHECKER_LIMIT") or "10000")


def stall_minutes() -> int:
    return int(os.environ.get("PIPELINE_STALL_MINUTES") or 10)


def _money(value: object) -> Decimal | None:
    try:
        return None if value is None else Decimal(str(value))
    except InvalidOperation:
        return None


def case_amount(case: dict) -> Decimal | None:
    """The money code computed for this case: the draft total, else refund + compensation."""
    total = _money(case.get("draft_total"))
    if total is not None:
        return total
    parts = [_money(case.get("refund")), _money(case.get("compensation"))]
    known = [p for p in parts if p is not None]
    return sum(known, Decimal("0.00")) or None  # nothing verified: no amount, not "0.00"


def needs_checker(case: dict, body: str | None = None) -> bool:
    """Over the limit by the computed amount, or by any amount written in the reply
    itself (a case with no computed facts must not be a way around the checker)."""
    amounts = [case_amount(case)] + [a.value for a in signals.find_amounts(body or "")]
    return any(a is not None and a > checker_limit() for a in amounts)


def is_closed_escalation(case: dict) -> bool:
    """Escalations made before the chain existed finished the case (decided_at is set)."""
    return case["status"] == "escalated" and case.get("decided_at") is not None


def is_stalled(case: dict, now: datetime | None = None) -> bool:
    if case["status"] not in RUNNING:
        return False
    return (now or datetime.now(UTC)) - case["updated_at"] > timedelta(minutes=stall_minutes())


def decorate(case: dict) -> dict:
    """Add the fields the console shows. Money leaves as a Decimal (JSON string)."""
    return case | {"amount": case_amount(case), "needs_checker": needs_checker(case),
                   "stalled": is_stalled(case), "level_name": LEVELS[case.get("escalation_level") or 1]}
