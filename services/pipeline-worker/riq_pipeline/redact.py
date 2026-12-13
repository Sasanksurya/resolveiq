"""PII redaction before any model sees complaint text.

Presidio finds the PII: spaCy (en_core_web_sm) for names, Presidio's email and
card recognizers, and custom recognizers for Indian identifiers (PAN, Aadhaar,
UPI VPA, IFSC, Indian mobile numbers, bank account numbers). Each value is
replaced with a numbered placeholder such as <PERSON_1>; the same value always
gets the same placeholder.

Amounts, dates and transaction refs are never redacted (signals.protected_spans):
Verify and the draft need them, and they are not personal on their own.

The redaction map (placeholder -> original) stays server-side. Its repr hides
the values, and it is a separate object from the redacted text, so it cannot be
sent to an LLM by passing the text around.

The Presidio recognizers and engine are in redact_engine.py, loaded on first use, so a
small host does not pay for spaCy before there is a complaint to redact.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, NewType

from riq_pipeline.signals import Span, protected_spans

if TYPE_CHECKING:  # Presidio (with spaCy) is imported on the first redaction: it is slow to load
    from presidio_analyzer import AnalyzerEngine, RecognizerResult

RedactedText = NewType("RedactedText", str)  # the only text type llm.py accepts

SPACY_MODEL = "en_core_web_sm"
MIN_SCORE = 0.4
ENTITIES = ["PERSON", "EMAIL_ADDRESS", "CREDIT_CARD", "IN_PAN", "IN_AADHAAR", "UPI_VPA", "IN_IFSC",
            "IN_PHONE", "BANK_ACCOUNT"]
PLACEHOLDER = {"EMAIL_ADDRESS": "EMAIL", "CREDIT_CARD": "CARD", "IN_PAN": "PAN", "IN_AADHAAR": "AADHAAR",
               "UPI_VPA": "UPI_ID", "IN_IFSC": "IFSC", "IN_PHONE": "PHONE", "BANK_ACCOUNT": "ACCOUNT"}
PLACEHOLDER_RE = re.compile(r"<(?:PERSON|EMAIL|CARD|PAN|AADHAAR|UPI_ID|IFSC|PHONE|ACCOUNT)_\d+>")


# ---------- result ----------


@dataclass(frozen=True)
class RedactionMap:
    """placeholder -> original value. Server-side only; never printed, logged or sent to an LLM."""

    values: dict[str, str] = field(default_factory=dict, repr=False)

    def __repr__(self) -> str:
        return f"RedactionMap({len(self.values)} values hidden)"

    def restore(self, text: str) -> str:
        """Put the originals back (for an authorised analyst view later)."""
        return PLACEHOLDER_RE.sub(lambda m: self.values.get(m.group(0), m.group(0)), text)


@dataclass(frozen=True)
class Redacted:
    text: RedactedText
    mapping: RedactionMap
    counts: dict[str, int]  # entity type -> how many distinct values were redacted


# ---------- custom recognizers ----------


def verhoeff_valid(number: str) -> bool:
    """Aadhaar's check digit (Verhoeff). Cuts false positives on random 12-digit numbers."""
    d = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
         [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
         [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
         [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
    p = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
         [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
         [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]
    digits = [int(c) for c in number if c.isdigit()]
    check = 0
    for i, digit in enumerate(reversed(digits)):
        check = d[check][p[i % 8][digit]]
    return check == 0


_NAME = r"[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3}"
_TITLE = r"(?:Mr|Mrs|Ms|Miss|Dr|Shri|Smt|Sri|Kumari)"
# spaCy's small model tags many Hinglish and banking words as names. Its PERSON
# hits are kept only when they look like a full name: 2-4 Capitalised words,
# none of them a known non-name. Single names are caught by NAME_PATTERNS instead
# ("my name is ...", titles, signatures).
_TITLE_WORD = re.compile(r"^[A-Z][a-z]+$")
NOT_NAMES = frozenset("""mera meri mere naam bhai kal aaj jaldi abhi paise paisa refund txn
    dear sir madam regards thanks please kindly bank branch account atm upi card loan""".split())
# The leading phrase is case-insensitive, the name must be Capitalised: (?i:...) scopes the flag.
NAME_PATTERNS = [
    rf"(?i:\bmy\s+name\s+is|\bthis\s+is|\bmera\s+naam|\bnaam)\s+(?P<pii>{_NAME})",
    rf"\b{_TITLE}\.?\s+(?P<pii>{_NAME})",
    rf"(?i:\b(?:regards|thanks|thank\s+you|sincerely|yours\s+(?:truly|faithfully)|dhanyavaad))[,.!]?\s*\n\s*"
    rf"(?:{_TITLE}\.?\s+)?(?P<pii>{_NAME})",
    rf"(?i:\b(?:my\s+(?:son|daughter|wife|husband|father|mother|brother|sister)))\s+(?P<pii>{_NAME})",
]
ACCOUNT_CONTEXT = r"(?:a/c|acct|account|acc)(?:\s*(?:no\.?|number|num|#))?\s*(?:is\s*)?[:\-#.]?\s*"


_analyzer_lock = threading.Lock()


def analyzer() -> AnalyzerEngine:
    """Built once per process: loading spaCy takes about a second (many on a small host).
    Locked, so two first requests can't each load it."""
    with _analyzer_lock:
        return _analyzer()


@lru_cache(maxsize=1)
def _analyzer() -> AnalyzerEngine:
    from riq_pipeline.redact_engine import build_analyzer

    return build_analyzer()


# ---------- redaction ----------


def redact(text: str) -> Redacted:
    results = analyzer().analyze(text=text, language="en", entities=ENTITIES, score_threshold=MIN_SCORE)
    keep = protected_spans(text)
    cleaned = [c for r in results if (c := _clean(text, r, keep)) is not None]
    spans = _resolve(text, cleaned)
    return _replace(text, spans)


def _clean(text: str, r: RecognizerResult, keep: list[Span]) -> RecognizerResult | None:
    """Drop results that touch protected spans; trim spaCy names down to the name itself."""
    if r.entity_type == "PERSON" and _from_spacy(r):
        r = _trim_name(text, r)
        if r is None:
            return None
    if any(r.start < k[1] and k[0] < r.end for k in keep):
        return None
    return r


def _from_spacy(r: RecognizerResult) -> bool:
    return (r.recognition_metadata or {}).get(r.RECOGNIZER_NAME_KEY) == "SpacyRecognizer"


def _is_name_word(word: str) -> bool:
    return bool(_TITLE_WORD.match(word)) and word.lower() not in NOT_NAMES


def _trim_name(text: str, r: RecognizerResult) -> RecognizerResult | None:
    """'Mera naam Priya Sharma hai' -> 'Priya Sharma'. Keep only 2-4 Capitalised name words.

    (Presidio drops a pattern match that sits inside a longer spaCy match, so the
    spaCy span must be trimmed, not thrown away.)
    """
    words = [(m.start() + r.start, m.end() + r.start, m.group(0))
             for m in re.finditer(r"\S+", text[r.start:r.end])]
    words = [(s, e, w.strip(".,;:!?")) for s, e, w in words]
    while words and not _is_name_word(words[0][2]):
        words.pop(0)
    while words and not _is_name_word(words[-1][2]):
        words.pop()
    if not 2 <= len(words) <= 4 or not all(_is_name_word(w) for _, _, w in words):
        return None
    start, end = words[0][0], words[0][0] + len(text[words[0][0]:words[-1][1]].rstrip(".,;:!?"))
    return type(r)("PERSON", start, end, r.score, recognition_metadata=r.recognition_metadata)


def _resolve(text: str, results: list[RecognizerResult]) -> list[RecognizerResult]:
    """Drop overlaps: highest score wins, then the longer span."""
    chosen: list[RecognizerResult] = []
    for r in sorted(results, key=lambda r: (-r.score, -(r.end - r.start), r.start)):
        if all(r.end <= c.start or c.end <= r.start for c in chosen):
            chosen.append(r)
    return sorted(chosen, key=lambda r: r.start)


def _replace(text: str, spans: list[RecognizerResult]) -> Redacted:
    """Same value (ignoring spaces, dashes and case) -> same placeholder."""
    by_value: dict[tuple[str, str], str] = {}
    originals: dict[str, str] = {}
    counts: dict[str, int] = {}
    pieces, last = [], 0
    for r in spans:
        kind = PLACEHOLDER.get(r.entity_type, r.entity_type)
        value = text[r.start:r.end]
        key = (kind, re.sub(r"[\s-]", "", value).lower())
        if key not in by_value:
            counts[kind] = counts.get(kind, 0) + 1
            by_value[key] = f"<{kind}_{counts[kind]}>"
            originals[by_value[key]] = value
        pieces += [text[last:r.start], by_value[key]]
        last = r.end
    pieces.append(text[last:])
    return Redacted(RedactedText("".join(pieces)), RedactionMap(originals), counts)
