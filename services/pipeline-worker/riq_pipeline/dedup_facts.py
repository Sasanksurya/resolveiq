"""Facts for hybrid de-duplication: amount, date and identifier pulled from complaint text by regex.

Two complaints from the same customer are a likely re-filing when they name the
same amount AND the same date AND the same identifier (UPI ID, account, card +
merchant, loan number, ATM). Amount + identifier is enough when either complaint
gives no date. Embedding similarity misses these when the complaint is retold in
other words or in Hinglish / Telugu-English; plain facts survive the retelling.

Run on the RAW text at intake (redaction masks UPI IDs and account numbers).
Identifiers are stored only as keyed hashes (HMAC-SHA256 with DEDUP_HASH_KEY),
never as values, so riq.cases still holds no PII. Amounts and dates are not
PII (redaction keeps them too) and are stored as normalised strings.

Pure regex: no LLM, deterministic, cheap.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field

DEFAULT_HASH_KEY = "resolveiq-dev-dedup"  # set DEDUP_HASH_KEY in .env for a real deployment

MONTHS = {m: i for i, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
     ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
     ("oct", "october"), ("nov", "november"), ("dec", "december")], start=1) for m in names}
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))

_NUM = r"\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_AMOUNT_BEFORE = re.compile(rf"(?:₹|\bRs\.?|\bINR|\$)\s*({_NUM})", re.I)
_AMOUNT_AFTER = re.compile(rf"\b({_NUM})\s*(?:/-|rupees\b|rupaye\b|rupay\b|rupiya\b|rs\b|inr\b)", re.I)

_DATE_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DATE_DMY = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b")  # Indian order: day first
_DATE_D_MON_Y = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH})\.?,?\s+(\d{{4}})\b", re.I)
_DATE_MON_D_Y = re.compile(rf"\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)

_UPI = re.compile(r"\b([\w.-]{2,}@[a-z]{2,})\b(?!\.\w)", re.I)          # handle@bank, not an email domain
_LOAN = re.compile(r"\b(LN\d{6,})\b|\bloan\s+(?:account\s+|a/c\s+)?(?:no\.?|number)?\s*[:#]?\s*([A-Z]{0,4}\d{6,})\b",
                   re.I)
_ACCOUNT = re.compile(r"\b(?:account|a/c|acct)\.?\s*(?:no\.?|number)?\s*[:#]?\s*(\d{9,18})\b", re.I)
_ENDING = re.compile(r"\b(card|account|a/c)\b[^.]{0,30}?\b(?:ending|ends)\s*(?:in|with)?\s*[x*]*(\d{4})\b", re.I)
_ATM_ID = re.compile(r"\bATM\s*(?:id|no\.?|number)\s*[:#]?\s*([A-Z0-9-]{4,})\b", re.I)
_ATM_PLACE = re.compile(r"\bATM\s+(?:at\s+|in\s+)?([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)\s+(\d{3,6})\b")
# Card merchant: "at X on", "at X." or Hinglish / Telugu-English "X pe/par/lo card".
_MERCHANT_AT = re.compile(r"\bat\s+([A-Z][\w&'.-]*(?:(?:,\s|\s)(?:and\s)?[A-Z][\w&'.-]*){0,4})(?=\s+(?:on|for|with|appears)\b|[.,])")
_MERCHANT_HI = re.compile(r"\b([A-Z][\w&'.-]*(?:(?:,\s|\s)(?:and\s)?[A-Z][\w&'.-]*){0,4})\s+(?:pe|par|lo|mein)\s+card\b")
_CARD_CONTEXT = re.compile(r"\b(card|swipe|pos|merchant|charged twice|double charge)\b", re.I)
_NOT_MERCHANT = {"atm", "the atm", "branch", "the branch", "bank"}


class DedupFacts(BaseModel):
    """Normalised facts. ids are keyed hashes like 'upi:3f9a...', never raw values."""

    amounts: list[str] = Field(default_factory=list)   # "8221.95"
    dates: list[str] = Field(default_factory=list)     # ISO "2026-10-27"
    ids: list[str] = Field(default_factory=list)       # "<kind>:<hmac hex>"

    @property
    def empty(self) -> bool:
        return not (self.amounts or self.dates or self.ids)


def _amount(raw: str) -> str | None:
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None
    return f"{value:.2f}" if value > 0 else None


def _date(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def extract_amounts(text: str) -> list[str]:
    found = [_amount(m.group(1)) for rx in (_AMOUNT_BEFORE, _AMOUNT_AFTER) for m in rx.finditer(text)]
    return sorted({a for a in found if a})


def extract_dates(text: str) -> list[str]:
    found = [_date(int(y), int(m), int(d)) for y, m, d in _DATE_ISO.findall(text)]
    found += [_date(int(y), int(m), int(d)) for d, m, y in _DATE_DMY.findall(text)]
    found += [_date(int(y), MONTHS[mon.lower()], int(d)) for d, mon, y in _DATE_D_MON_Y.findall(text)]
    found += [_date(int(y), MONTHS[mon.lower()], int(d)) for mon, d, y in _DATE_MON_D_Y.findall(text)]
    return sorted({d for d in found if d})


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9@.]+", " ", value.lower()).strip()


def extract_identifiers(text: str) -> list[tuple[str, str]]:
    """(kind, normalised value) pairs. Values are raw here; hash before storing."""
    out: set[tuple[str, str]] = set()
    out |= {("upi", m.lower()) for m in _UPI.findall(text)}
    out |= {("loan", (a or b).upper()) for a, b in _LOAN.findall(text)}
    out |= {("account", n) for n in _ACCOUNT.findall(text)}
    out |= {("card" if kind.lower() == "card" else "account", f"*{last4}") for kind, last4 in _ENDING.findall(text)}
    out |= {("atm", v.upper()) for v in _ATM_ID.findall(text)}
    out |= {("atm", f"{_norm(place)} {code}") for place, code in _ATM_PLACE.findall(text)}
    if _CARD_CONTEXT.search(text):
        for rx in (_MERCHANT_AT, _MERCHANT_HI):
            out |= {("merchant", _norm(m)) for m in rx.findall(text) if _norm(m) not in _NOT_MERCHANT}
    return sorted(out)


def hash_id(kind: str, value: str, key: str | None = None) -> str:
    secret = (key or os.environ.get("DEDUP_HASH_KEY") or DEFAULT_HASH_KEY).encode()
    return f"{kind}:{hmac.new(secret, f'{kind}:{value}'.encode(), hashlib.sha256).hexdigest()[:20]}"


def extract_facts(text: str, key: str | None = None) -> DedupFacts:
    return DedupFacts(amounts=extract_amounts(text), dates=extract_dates(text),
                      ids=sorted({hash_id(k, v, key) for k, v in extract_identifiers(text)}))


def facts_match(a: DedupFacts | None, b: DedupFacts | None) -> bool:
    """Same amount AND same identifier, AND same date unless either complaint has no date."""
    if a is None or b is None:
        return False
    if not (set(a.amounts) & set(b.amounts)) or not (set(a.ids) & set(b.ids)):
        return False
    if a.dates and b.dates:
        return bool(set(a.dates) & set(b.dates))
    return True
