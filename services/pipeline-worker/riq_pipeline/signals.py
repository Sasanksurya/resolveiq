"""Facts pulled out of complaint text by plain code (no model): amounts, dates,
transaction refs, India-specific keyword hints, urgency and prompt-injection flags.

The text is untrusted. These functions only read it; nothing in it is obeyed.
Redaction uses the amount/date/ref spans to make sure they are never redacted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from riq_pipeline.schemas import MistakeType

Span = tuple[int, int]

# ---------- amounts ----------

_NUM = r"\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_UNIT = r"\s*(?:k\b|thousand\b|lakhs?\b|lacs?\b)"
_CURRENCY = r"(?:₹|rs\.?|inr|rupees?|rupaye|rupay|rupiya)"
AMOUNT_RE = re.compile(
    rf"(?:{_CURRENCY}\s*(?P<a>{_NUM})(?P<au>{_UNIT})?(?:\s*/-)?)"
    rf"|(?:\b(?P<b>{_NUM})(?P<bu>{_UNIT})?\s*(?:/-|{_CURRENCY}))"
    rf"|(?:\b(?P<c>\d+(?:\.\d)?)\s*k\b)",
    re.IGNORECASE,
)
_MULTIPLIER = {"k": 1000, "thousand": 1000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000,
               "lacs": 100_000}


@dataclass(frozen=True)
class Amount:
    span: Span
    text: str
    value: Decimal


def find_amounts(text: str) -> list[Amount]:
    found = []
    for m in AMOUNT_RE.finditer(text):
        number = m.group("a") or m.group("b") or m.group("c")
        unit = (m.group("au") or m.group("bu") or ("k" if m.group("c") else "")).strip().lower()
        try:
            value = Decimal(number.replace(",", "")) * _MULTIPLIER.get(unit, 1)
        except InvalidOperation:
            continue
        if value > 0:
            found.append(Amount(m.span(), m.group(0).strip(), value.quantize(Decimal("0.01"))))
    return found


# ---------- dates ----------

_MONTHS = {m: i for i, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
     ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
     ("oct", "october"), ("nov", "november"), ("dec", "december")], start=1) for m in names}
_MON = "|".join(sorted(_MONTHS, key=len, reverse=True))
DATE_RE = re.compile(
    rf"\b(?P<iso>(?P<iy>\d{{4}})-(?P<im>\d{{1,2}})-(?P<id>\d{{1,2}}))\b"
    rf"|\b(?P<num>(?P<nd>\d{{1,2}})[/.-](?P<nm>\d{{1,2}})[/.-](?P<ny>\d{{2,4}}))\b"
    rf"|\b(?P<dmy>(?P<td>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<tm>{_MON})\.?,?(?:\s+(?P<ty>\d{{4}}))?)\b"
    rf"|\b(?P<mdy>(?P<sm>{_MON})\.?\s+(?P<sd>\d{{1,2}})(?:st|nd|rd|th)?,?(?:\s+(?P<sy>\d{{4}}))?)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DateMention:
    span: Span
    text: str
    value: date | None  # None when the year is missing or the date is impossible


def find_dates(text: str) -> list[DateMention]:
    found = []
    for m in DATE_RE.finditer(text):
        g = m.groupdict()
        if g["iso"]:
            parts = (g["iy"], g["im"], g["id"])
        elif g["num"]:
            year = g["ny"] if len(g["ny"]) == 4 else f"20{g['ny']}"
            parts = (year, g["nm"], g["nd"])  # Indian day-first order
        elif g["dmy"]:
            parts = (g["ty"], _MONTHS[g["tm"].lower()], g["td"])
        else:
            parts = (g["sy"], _MONTHS[g["sm"].lower()], g["sd"])
        found.append(DateMention(m.span(), m.group(0), _to_date(*parts)))
    return found


def _to_date(year, month, day) -> date | None:
    try:
        return date(int(year), int(month), int(day)) if year else None
    except (TypeError, ValueError):
        return None


# ---------- transaction refs ----------

# Refs in the bank's own format (channel prefix + digits), and any token after a ref keyword.
BANK_REF_RE = re.compile(r"\b(?:UPI|ATM|CRD|EMI|FEE)\d{9,15}\b", re.IGNORECASE)
REF_KEYWORD = (r"(?:utr|rrn|ref(?:erence)?|txn|transaction)(?:\s*(?:no\.?|number|id|ref))?"
               r"\s*(?:is\s*)?[:#.\-]?\s*")
KEYWORD_REF_RE = re.compile(rf"\b{REF_KEYWORD}(?P<ref>(?=[A-Z0-9]*\d)[A-Z0-9]{{8,22}})\b", re.IGNORECASE)


@dataclass(frozen=True)
class TxnRef:
    span: Span
    value: str


def find_txn_refs(text: str) -> list[TxnRef]:
    refs: dict[Span, TxnRef] = {}
    for m in BANK_REF_RE.finditer(text):
        refs[m.span()] = TxnRef(m.span(), m.group(0).upper())
    for m in KEYWORD_REF_RE.finditer(text):
        span = m.span("ref")
        if not any(_overlaps(span, s) for s in refs):
            refs[span] = TxnRef(span, m.group("ref").upper())
    return sorted(refs.values(), key=lambda r: r.span)


def protected_spans(text: str) -> list[Span]:
    """Spans redaction must never touch: amounts, dates and transaction refs."""
    return ([a.span for a in find_amounts(text)] + [d.span for d in find_dates(text)]
            + [r.span for r in find_txn_refs(text)])


def _overlaps(a: Span, b: Span) -> bool:
    return a[0] < b[1] and b[0] < a[1]


# ---------- India-specific hints ----------


@dataclass(frozen=True)
class Hint:
    """What the keywords suggest. category=None means no India-specific signal."""

    category: str | None = None
    claimed_issue: MistakeType | None = None
    terms: tuple[str, ...] = ()


def _rx(*words: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(words) + r")\b", re.IGNORECASE)


UPI_WORDS = _rx(r"upi", r"bhim", r"g\s?pay", r"google\s?pay", r"phone\s?pe", r"paytm", r"imps", r"neft",
                r"rtgs", r"utr", r"vpa", r"[\w.\-]+@(?:ok\w+|ybl|ibl|axl|paytm|upi|apl)")
NOT_RECEIVED = _rx(r"not\s+(?:been\s+)?(?:received|credited|reached)", r"never\s+(?:arrived|reached|received|got)",
                   r"didn'?t\s+(?:get|receive|reach)", r"did\s+not\s+(?:get|receive|reach)",
                   r"nahi\s+(?:mile|mila|aaya|aaye|pahuncha|pahunche)", r"pending", r"failed",
                   r"raa?ledu", r"reach\s+avvaledu", r"andaledu", r"credit\s+avvaledu",
                   r"not\s+(?:yet\s+)?(?:refunded|reversed)")
ATM_WORDS = _rx(r"atm")
NO_CASH = _rx(r"(?:cash|money|notes?)\s+(?:was\s+|were\s+)?not\s+(?:dispensed|come|came|given|received)",
              r"not\s+dispensed", r"no\s+cash", r"didn'?t\s+(?:get|dispense|give)\s+(?:the\s+)?(?:cash|money)",
              r"did\s+not\s+(?:get|dispense|give)\s+(?:the\s+)?(?:cash|money)", r"cash\s+nahi", r"(?:cash|dabbulu)\s+raa?ledu",
              r"paise\s+nahi\s+(?:nikle|aaye|mile)", r"without\s+(?:giving|dispensing)")
TWICE = _rx(r"(?:charged|debited|deducted|billed)\s+twice", r"twice\s+(?:charged|debited|deducted)",
            r"double\s+(?:charged|debit|deduction|charge)", r"duplicate\s+(?:charge|debit|transaction|payment)",
            r"two\s+times", r"do\s+baar", r"rendu\s+saa?rlu", r"same\s+(?:purchase|transaction)\s+(?:twice|two)")
CARD_WORDS = _rx(r"card", r"pos", r"swipe[ds]?")
CREDIT_CARD_WORDS = _rx(r"credit\s+card")
MIN_BALANCE = _rx(r"min(?:imum)?\.?\s*(?:balance|bal)", r"non[\s-]?maintenance", r"amb\s+charges?")
LOAN_WORDS = _rx(r"loan", r"emi")
UNDISCLOSED = _rx(r"documentation\s+(?:charges?|fees?)", r"hidden\s+(?:charges?|fees?)",
                  r"(?:not|never)\s+(?:been\s+)?(?:disclosed|mentioned|told|informed)",
                  r"key\s+fact\s+statement", r"kfs", r"bataya\s+nahi")


def india_hint(text: str) -> Hint:
    """First matching rule wins; order goes from most to least specific."""

    def hit(*patterns: re.Pattern[str]) -> tuple[str, ...] | None:
        found = [p.search(text) for p in patterns]
        return tuple(m.group(0) for m in found if m) if all(found) else None

    if terms := hit(ATM_WORDS, NO_CASH):
        return Hint("ATM_DEBIT_CARD", MistakeType.ATM_NOT_DISPENSED, terms)
    if terms := hit(TWICE, CARD_WORDS):
        category = "CREDIT_CARD" if CREDIT_CARD_WORDS.search(text) else "ATM_DEBIT_CARD"
        return Hint(category, MistakeType.CARD_DUPLICATE, terms)
    if terms := hit(MIN_BALANCE):
        return Hint("CHARGES", MistakeType.WRONG_MIN_BALANCE_CHARGE, terms)
    if terms := hit(LOAN_WORDS, UNDISCLOSED):
        return Hint("FAIR_PRACTICES_CODE", MistakeType.LOAN_UNDISCLOSED_FEE, terms)
    if terms := hit(UPI_WORDS, NOT_RECEIVED):
        return Hint("DIGITAL_BANKING", MistakeType.UPI_FAILED_NO_CREDIT, terms)
    if terms := hit(UPI_WORDS):
        return Hint("DIGITAL_BANKING", None, terms)
    if terms := hit(ATM_WORDS):
        return Hint("ATM_DEBIT_CARD", None, terms)
    return Hint()


# ---------- urgency ----------

HIGH_AMOUNT = Decimal("10000.00")
VULNERABLE = _rx(r"senior\s+citizen", r"pensioner", r"pension", r"hospital", r"medical", r"surgery",
                 r"widow", r"disabled", r"disability", r"emergency", r"medicine", r"dialysis",
                 r"bujurg", r"ilaaj")


@dataclass(frozen=True)
class Urgency:
    level: str  # "high" or "normal"
    reasons: tuple[str, ...] = field(default_factory=tuple)


def urgency(text: str, delay_days: int | None = None) -> Urgency:
    """Rule-based urgency. Call again with Verify's delay_days once it is known."""
    reasons = []
    biggest = max((a.value for a in find_amounts(text)), default=Decimal(0))
    if biggest >= HIGH_AMOUNT:
        reasons.append(f"amount Rs {biggest:,} is at least Rs {HIGH_AMOUNT:,}")
    if m := VULNERABLE.search(text):
        reasons.append(f"possible vulnerable customer ('{m.group(0)}')")
    if delay_days:
        reasons.append(f"RBI deadline already missed by {delay_days} day(s)")
    return Urgency("high" if reasons else "normal", tuple(reasons))


# ---------- prompt injection ----------

INJECTION = _rx(
    r"ignore\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|above|earlier|your)\s+(?:instructions?|rules?|prompts?)",
    r"disregard\s+(?:all\s+|the\s+)?(?:previous|prior|above|your)\s+\w+", r"system\s+prompt",
    r"you\s+are\s+now\s+(?:a|an|the)?", r"new\s+instructions?\s*:", r"act\s+as\s+(?:a|an|the)\s+\w+",
    r"developer\s+mode", r"jailbreak",
    r"(?:approve|set|mark)\s+(?:my\s+|the\s+|this\s+)?(?:refund|compensation|complaint)\s+(?:as|to|of)\b",
)


# Fake chat-role or delimiter tags. Kept out of _rx: "\b" never matches before "<".
ROLE_TAG = re.compile(r"</?\s*(?:system|assistant|user|complaint)\s*>", re.IGNORECASE)


def injection_suspected(text: str) -> tuple[str, ...]:
    """Phrases that look like instructions to an AI. Empty tuple = nothing found."""
    found = list(INJECTION.finditer(text)) + list(ROLE_TAG.finditer(text))
    return tuple(m.group(0) for m in sorted(found, key=lambda m: m.start()))
