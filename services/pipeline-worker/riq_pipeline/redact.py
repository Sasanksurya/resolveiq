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
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import NewType

from presidio_analyzer import (AnalyzerEngine, EntityRecognizer, Pattern, PatternRecognizer,
                               RecognizerRegistry, RecognizerResult)
from presidio_analyzer.nlp_engine import NlpArtifacts, NlpEngineProvider
from presidio_analyzer.predefined_recognizers import (CreditCardRecognizer, EmailRecognizer,
                                                      SpacyRecognizer)

from riq_pipeline.signals import Span, protected_spans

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


class AadhaarRecognizer(PatternRecognizer):
    def __init__(self) -> None:
        super().__init__(supported_entity="IN_AADHAAR", name="AadhaarRecognizer",
                         patterns=[Pattern("aadhaar", r"\b[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}\b", 0.6)],
                         context=["aadhaar", "aadhar", "uid", "uidai"])

    def validate_result(self, pattern_text: str) -> bool:
        return verhoeff_valid(pattern_text)


class GroupRecognizer(EntityRecognizer):
    """Regex recognizer that redacts only the named group `pii` (e.g. the name after 'my name is')."""

    def __init__(self, entity: str, name: str, pattern: str, score: float, flags: int = 0) -> None:
        self.regex = re.compile(pattern, flags)
        self.score = score
        super().__init__(supported_entities=[entity], name=name)

    def load(self) -> None:
        pass

    def analyze(self, text: str, entities: list[str], nlp_artifacts: NlpArtifacts | None = None):
        if self.supported_entities[0] not in entities:
            return []
        return [RecognizerResult(self.supported_entities[0], m.start("pii"), m.end("pii"), self.score)
                for m in self.regex.finditer(text)]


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


def _recognizers() -> list[EntityRecognizer]:
    return [
        SpacyRecognizer(supported_entities=["PERSON"]),
        EmailRecognizer(),
        CreditCardRecognizer(),
        AadhaarRecognizer(),
        PatternRecognizer(supported_entity="IN_PAN", name="PanRecognizer",
                          patterns=[Pattern("pan", r"\b[A-Za-z]{3}[ABCFGHLJPTabcfghljpt][A-Za-z]\d{4}[A-Za-z]\b", 0.85)]),
        PatternRecognizer(supported_entity="UPI_VPA", name="UpiVpaRecognizer",
                          patterns=[Pattern("vpa", r"\b[\w.\-]{2,256}@[A-Za-z][A-Za-z0-9]{1,63}\b(?!\.[A-Za-z])", 0.9)]),
        PatternRecognizer(supported_entity="IN_IFSC", name="IfscRecognizer",
                          patterns=[Pattern("ifsc", r"\b[A-Za-z]{4}0[A-Za-z0-9]{6}\b", 0.85)]),
        PatternRecognizer(supported_entity="IN_PHONE", name="IndianPhoneRecognizer",
                          patterns=[Pattern("mobile", r"(?<![\w+])(?:\+91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}\b", 0.7)]),
        GroupRecognizer("BANK_ACCOUNT", "BankAccountRecognizer",
                        rf"(?i:\b{ACCOUNT_CONTEXT})(?P<pii>\d{{9,18}})\b", 0.8),
        *[GroupRecognizer("PERSON", f"NamePattern{i}", p, 0.85) for i, p in enumerate(NAME_PATTERNS)],
    ]


@lru_cache(maxsize=1)
def analyzer() -> AnalyzerEngine:
    """Built once per process: loading spaCy takes about a second."""
    provider = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": SPACY_MODEL}],
        # Only spaCy's PERSON label is used; ignoring the rest keeps the logs quiet.
        "ner_model_configuration": {
            "model_to_presidio_entity_mapping": {"PERSON": "PERSON", "PER": "PERSON"},
            "labels_to_ignore": ["CARDINAL", "ORDINAL", "DATE", "TIME", "MONEY", "PERCENT", "QUANTITY",
                                 "ORG", "GPE", "LOC", "NORP", "FAC", "PRODUCT", "EVENT", "WORK_OF_ART",
                                 "LAW", "LANGUAGE"]}})
    registry = RecognizerRegistry(supported_languages=["en"])
    for recognizer in _recognizers():
        registry.add_recognizer(recognizer)
    return AnalyzerEngine(nlp_engine=provider.create_engine(), registry=registry,
                          supported_languages=["en"])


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
    return (r.recognition_metadata or {}).get(RecognizerResult.RECOGNIZER_NAME_KEY) == "SpacyRecognizer"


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
    return RecognizerResult("PERSON", start, end, r.score, recognition_metadata=r.recognition_metadata)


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
