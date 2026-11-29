"""Checks on an LLM draft before any human sees it. Pure code, no model.

A draft passes only if:
  * every rupee amount in it is one code computed (refund, compensation, total,
    or the Rs 100/day rate), and the refund (and compensation, if any) appear;
  * every date in it is one code computed, written with its year, and the
    promised deadline equals the computed credit-by date;
  * every "N days" figure is the delay, the TAT, or a number in a cited clause;
  * it cites at least one clause, and only clauses that retrieval returned;
  * it contains no redaction placeholders and no personal data (redact() finds nothing).

Errors are short and contain no PII, so they can go back to the LLM for one retry
and into the audit log.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from pydantic import BaseModel

from riq_pipeline import money, signals
from riq_pipeline.redact import PLACEHOLDER_RE, redact

DAY_COUNT_RE = re.compile(r"\b(\d{1,3})\s*(?:calendar\s+|working\s+|business\s+)?days?\b", re.IGNORECASE)


class DraftFacts(BaseModel):
    """Everything the draft is allowed to state as a number or date. All computed by code."""

    txn_ref: str
    refund: Decimal
    compensation: Decimal
    total: Decimal
    txn_date: date
    rbi_deadline: date | None
    delay_days: int
    tat_days: int | None
    as_of: date
    credit_by: date

    def amounts(self) -> set[Decimal]:
        allowed = {self.refund, self.total, money.COMPENSATION_PER_DAY}
        if self.compensation > 0:
            allowed.add(self.compensation)
        return allowed

    def dates(self) -> set[date]:
        return {d for d in (self.txn_date, self.rbi_deadline, self.as_of, self.credit_by) if d}


def check(body_parts: list[str], citations: list[str], deadline: date, facts: DraftFacts,
          allowed_ids: list[str], clause_texts: list[str]) -> list[str]:
    """Return a list of problems; empty means the draft passes."""
    text = "\n".join(body_parts)
    return (_amounts(text, facts) + _dates(text, deadline, facts) + _day_counts(text, facts, clause_texts)
            + _citations(citations, allowed_ids) + _pii(text))


def _amounts(text: str, facts: DraftFacts) -> list[str]:
    found = signals.find_amounts(text)
    allowed = facts.amounts()
    errors = [f"amount '{a.text}' is not one of the computed amounts" for a in found if a.value not in allowed]
    values = {a.value for a in found}
    if facts.refund not in values:
        errors.append(f"the refund Rs {facts.refund:,} is not stated")
    if facts.compensation > 0 and facts.compensation not in values:
        errors.append(f"the compensation Rs {facts.compensation:,} is not stated")
    return errors


def _dates(text: str, deadline: date, facts: DraftFacts) -> list[str]:
    errors = []
    for d in signals.find_dates(text):
        if d.value is None:
            errors.append(f"date '{d.text}' has no year or is not a real date")
        elif d.value not in facts.dates():
            errors.append(f"date '{d.text}' is not one of the computed dates")
    if deadline != facts.credit_by:
        errors.append(f"deadline {deadline} must be the computed credit-by date {facts.credit_by}")
    return errors


def _day_counts(text: str, facts: DraftFacts, clause_texts: list[str]) -> list[str]:
    allowed = {facts.delay_days} | ({facts.tat_days} if facts.tat_days else set())
    for clause in clause_texts:
        allowed |= {int(n) for n in re.findall(r"\b(\d{1,3})\b", clause)}
    allowed |= {int(n) for n in re.findall(r"T\s*\+\s*(\d)", text)}  # "T + 1 day" quotes the rule itself
    return [f"'{m.group(0)}' is not a computed or cited number of days"
            for m in DAY_COUNT_RE.finditer(text) if int(m.group(1)) not in allowed]


def _citations(citations: list[str], allowed_ids: list[str]) -> list[str]:
    if not citations:
        return ["no clause is cited"]
    return [f"citation '{c}' was not retrieved" for c in citations if c not in allowed_ids]


def pii_errors(text: str) -> list[str]:
    """Placeholder and personal-data checks only (for replies with no computed facts)."""
    return _pii(text)


def _pii(text: str) -> list[str]:
    errors = [f"placeholder {p} must not appear in a reply" for p in sorted(set(PLACEHOLDER_RE.findall(text)))]
    found = redact(text).counts
    errors += [f"personal data found ({kind})" for kind in sorted(found)]
    return errors
