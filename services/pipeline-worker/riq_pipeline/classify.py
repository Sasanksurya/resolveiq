"""Classify a redacted complaint into an RBI category, with an LLM second opinion when needed.

1. The Stage 3 model (ml-service /classify) gives a CFPB product, its RBI category
   and a confidence.
2. India keyword hints (signals.india_hint) give an RBI category from words the
   US-trained model has never seen (UPI, ATM, KFS, minimum balance...).
3. The LLM is asked when the model is unsure (confidence < threshold), when the
   hints disagree with the model, or when ml-service is down. Its answer must
   validate against a Pydantic model whose category is one of the RBI categories.
   If it fails twice, the case goes to a human.

Urgency, amounts, refs and the injection check are plain code (signals.py).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, create_model

from riq_pipeline import signals
from riq_pipeline.config import load_env
from riq_pipeline.hawkxdr import report_injection_phrases
from riq_pipeline.llm import GuardBlocked, LLMFailed, StructuredLLM
from riq_pipeline.ml_client import MLClient, MLServiceError, ModelPrediction
from riq_pipeline.prompts import PromptText
from riq_pipeline.prompts import load as load_prompt
from riq_pipeline.redact import RedactedText
from riq_pipeline.schemas import MistakeType

DEFAULT_THRESHOLD = 0.75
CATEGORY_MAP = Path(__file__).resolve().parents[3] / "config" / "category_map.yaml"


@lru_cache(maxsize=1)
def rbi_categories() -> dict[str, str]:
    """RBI category code -> description, from config/category_map.yaml."""
    load_env()
    path = Path(os.environ.get("CATEGORY_MAP_PATH") or CATEGORY_MAP)
    with path.open(encoding="utf-8") as f:
        return dict(yaml.safe_load(f)["categories"])


def confidence_threshold() -> float:
    load_env()
    return float(os.environ.get("CLASSIFIER_CONFIDENCE_THRESHOLD") or DEFAULT_THRESHOLD)


@lru_cache(maxsize=1)
def second_opinion_schema() -> type[BaseModel]:
    """LLM output: one RBI category, an optional mistake type, and a short reason."""
    return create_model(
        "SecondOpinion",
        rbi_category=(Literal[tuple(rbi_categories())], ...),  # type: ignore[valid-type]
        claimed_issue=(MistakeType | None, None),
        reason=(str, Field(max_length=400)),
    )


def system_prompt() -> PromptText:
    """config/prompts/classify_second_opinion.md, filled with the categories and mistake types."""
    categories = "\n".join(f"- {code}: {text}" for code, text in rbi_categories().items())
    issues = "\n".join(f"- {m.value}" for m in MistakeType)
    return load_prompt("classify_second_opinion").render(categories=categories, issues=issues)


class Classification(BaseModel):
    rbi_category: str
    source: Literal["model", "llm"]
    model_product: str | None = None
    model_category: str | None = None
    model_confidence: float | None = None
    model_version: str | None = None
    hint_category: str | None = None
    hint_terms: list[str] = Field(default_factory=list)
    second_opinion_asked: bool = False
    second_opinion_reasons: list[str] = Field(default_factory=list)
    second_opinion_prompt: str | None = None   # e.g. "classify_second_opinion@v1"
    llm_category: str | None = None
    llm_reason: str | None = None
    claimed_issue: MistakeType | None = None
    txn_refs: list[str] = Field(default_factory=list)
    amounts: list[str] = Field(default_factory=list)  # as written, e.g. "Rs 12,000"
    urgency: Literal["high", "normal"] = "normal"
    urgency_reasons: list[str] = Field(default_factory=list)
    injection_phrases: list[str] = Field(default_factory=list)
    needs_human: bool = False
    needs_human_reasons: list[str] = Field(default_factory=list)


def classify(text: RedactedText, ml: MLClient, llm: StructuredLLM, threshold: float | None = None) -> Classification:
    threshold = confidence_threshold() if threshold is None else threshold
    hint = signals.india_hint(text)
    prediction, why = _model_prediction(text, ml)
    why += _second_opinion_triggers(prediction, hint, threshold)

    result = _base(text, prediction, hint)
    if why:
        _ask_llm(result, text, llm, why)
    if result.injection_phrases:
        result.needs_human = True
        result.needs_human_reasons.append("possible prompt injection in the complaint text")
        report_injection_phrases(len(result.injection_phrases))
    return result


def _model_prediction(text: RedactedText, ml: MLClient) -> tuple[ModelPrediction | None, list[str]]:
    try:
        return ml.classify(text), []
    except MLServiceError as exc:
        return None, [f"classifier unavailable ({exc})"]


def _second_opinion_triggers(prediction: ModelPrediction | None, hint: signals.Hint,
                             threshold: float) -> list[str]:
    if prediction is None:
        return []
    reasons = []
    if prediction.confidence < threshold:
        reasons.append(f"model confidence {prediction.confidence:.2f} < {threshold:.2f}")
    if hint.category and hint.category != prediction.rbi_category:
        reasons.append(f"keywords {list(hint.terms)} suggest {hint.category}, "
                       f"model says {prediction.rbi_category}")
    return reasons


def _base(text: RedactedText, prediction: ModelPrediction | None, hint: signals.Hint) -> Classification:
    level = signals.urgency(text)
    return Classification(
        rbi_category=prediction.rbi_category if prediction else (hint.category or "UNMAPPED"),
        source="model",
        model_product=prediction.product if prediction else None,
        model_category=prediction.rbi_category if prediction else None,
        model_confidence=prediction.confidence if prediction else None,
        model_version=prediction.model_version if prediction else None,
        hint_category=hint.category, hint_terms=list(hint.terms), claimed_issue=hint.claimed_issue,
        txn_refs=[r.value for r in signals.find_txn_refs(text)],
        amounts=[a.text for a in signals.find_amounts(text)],
        urgency=level.level, urgency_reasons=list(level.reasons),  # type: ignore[arg-type]
        injection_phrases=list(signals.injection_suspected(text)),
    )


def _ask_llm(result: Classification, text: RedactedText, llm: StructuredLLM, why: list[str]) -> None:
    result.second_opinion_asked = True
    result.second_opinion_reasons = why
    prompt = system_prompt()
    result.second_opinion_prompt = f"{prompt.prompt_id}@v{prompt.prompt_version}"
    try:
        opinion = llm.ask(prompt, text, second_opinion_schema())
    except GuardBlocked as exc:
        result.needs_human = True
        result.needs_human_reasons.append(f"LLM second opinion not used: {exc}")
        return
    except LLMFailed as exc:
        result.needs_human = True
        result.needs_human_reasons.append(f"LLM second opinion failed twice: {exc}")
        return
    result.rbi_category = opinion.rbi_category  # type: ignore[attr-defined]
    result.source = "llm"
    result.llm_category = opinion.rbi_category  # type: ignore[attr-defined]
    result.llm_reason = opinion.reason  # type: ignore[attr-defined]
    # Code's keyword rule wins on the mistake type; the LLM fills it in when code found none.
    result.claimed_issue = result.claimed_issue or opinion.claimed_issue  # type: ignore[attr-defined]
