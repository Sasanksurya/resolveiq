"""Presidio's side of redaction: the recognizers and the analyzer (see redact.py).

A module of its own because importing Presidio and spaCy costs seconds on a small host;
redact.py imports it on the first redaction.
"""

from __future__ import annotations

import re

from presidio_analyzer import (
    AnalyzerEngine,
    EntityRecognizer,
    Pattern,
    PatternRecognizer,
    RecognizerRegistry,
    RecognizerResult,
)
from presidio_analyzer.nlp_engine import NlpArtifacts, NlpEngineProvider
from presidio_analyzer.predefined_recognizers import CreditCardRecognizer, EmailRecognizer, SpacyRecognizer

from riq_pipeline.redact import ACCOUNT_CONTEXT, NAME_PATTERNS, SPACY_MODEL, verhoeff_valid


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


def build_analyzer() -> AnalyzerEngine:
    """Use redact.analyzer(), which builds this once per process."""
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
