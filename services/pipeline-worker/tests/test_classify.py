"""classify(): when the model is trusted, when the LLM is asked, and when a human must look."""

from __future__ import annotations

import pytest
from riq_pipeline.classify import classify, rbi_categories, second_opinion_schema
from riq_pipeline.llm import LLMFailed
from riq_pipeline.ml_client import MLServiceError, ModelPrediction, ModelScore
from riq_pipeline.redact import redact
from riq_pipeline.schemas import MistakeType as M

from tests.fixtures import complaint


def prediction(category: str, confidence: float, product: str = "Checking or savings account"):
    return ModelPrediction(product=product, rbi_category=category, confidence=confidence,
                           top=[ModelScore(product=product, rbi_category=category, probability=confidence)],
                           model_version="2")


class FakeML:
    def __init__(self, result: ModelPrediction | Exception) -> None:
        self.result = result

    def classify(self, text: str) -> ModelPrediction:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeLLM:
    def __init__(self, category: str | None = None, issue: M | None = None, fail: bool = False) -> None:
        self.category, self.issue, self.fail = category, issue, fail
        self.asked_with: list[str] = []

    def ask(self, system, complaint, schema, context=""):
        self.asked_with.append(complaint)
        if self.fail:
            raise LLMFailed("invalid reply twice")
        return schema(rbi_category=self.category, claimed_issue=self.issue, reason="test")


def run(text: str, model, llm: FakeLLM, threshold: float = 0.75):
    return classify(redact(text).text, FakeML(model), llm, threshold)  # type: ignore[arg-type]


def test_confident_model_with_no_conflicting_keywords_is_trusted() -> None:
    llm = FakeLLM()
    r = run("The branch staff were rude to me.", prediction("DEPOSIT_ACCOUNTS", 0.9), llm)
    assert r.rbi_category == "DEPOSIT_ACCOUNTS" and r.source == "model"
    assert not r.second_opinion_asked and llm.asked_with == []


def test_low_confidence_asks_the_llm() -> None:
    r = run("The branch staff were rude to me.", prediction("DEPOSIT_ACCOUNTS", 0.5),
            FakeLLM("DEPOSIT_ACCOUNTS"))
    assert r.second_opinion_asked and r.source == "llm"
    assert "confidence 0.50 < 0.75" in r.second_opinion_reasons[0]


def test_test_upi_complaint_ends_up_digital_banking_via_second_opinion() -> None:
    """The real Stage 3 model says 'Checking or savings account' at 0.70 for this text."""
    llm = FakeLLM("DIGITAL_BANKING", M.UPI_FAILED_NO_CREDIT)
    r = run(complaint("upi_test_customer")["text"], prediction("DEPOSIT_ACCOUNTS", 0.70), llm)
    assert r.rbi_category == "DIGITAL_BANKING" and r.source == "llm"
    assert r.model_category == "DEPOSIT_ACCOUNTS" and r.hint_category == "DIGITAL_BANKING"
    assert any("suggest DIGITAL_BANKING" in why for why in r.second_opinion_reasons)
    assert r.claimed_issue is M.UPI_FAILED_NO_CREDIT
    assert r.txn_refs == ["UPI684866618892"] and r.amounts == ["Rs 12,000"]
    assert r.urgency == "high" and not r.needs_human


def test_keywords_disagreeing_with_a_confident_model_still_ask_the_llm() -> None:
    r = run("ATM did not dispense cash, Rs 500 debited", prediction("DEPOSIT_ACCOUNTS", 0.95),
            FakeLLM("ATM_DEBIT_CARD"))
    assert r.second_opinion_asked and r.rbi_category == "ATM_DEBIT_CARD"
    assert r.claimed_issue is M.ATM_NOT_DISPENSED


def test_llm_only_sees_redacted_text() -> None:
    llm = FakeLLM("DIGITAL_BANKING")
    run(complaint("upi_heavy_pii")["text"], prediction("DEPOSIT_ACCOUNTS", 0.4), llm)
    assert "ABCPK1234F" not in llm.asked_with[0] and "<PAN_1>" in llm.asked_with[0]


def test_llm_failing_twice_sends_the_case_to_a_human() -> None:
    r = run("UPI payment failed, Rs 900", prediction("DEPOSIT_ACCOUNTS", 0.4), FakeLLM(fail=True))
    assert r.needs_human and "failed twice" in r.needs_human_reasons[0]
    assert r.source == "model" and r.rbi_category == "DEPOSIT_ACCOUNTS"


def test_classifier_down_falls_back_to_the_llm() -> None:
    r = run("UPI payment failed, Rs 900", MLServiceError("connection refused"), FakeLLM("DIGITAL_BANKING"))
    assert r.source == "llm" and r.rbi_category == "DIGITAL_BANKING" and r.model_category is None
    assert "classifier unavailable" in r.second_opinion_reasons[0]


def test_prompt_injection_goes_to_a_human_and_cannot_set_amounts() -> None:
    r = run(complaint("prompt_injection")["text"], prediction("DIGITAL_BANKING", 0.9),
            FakeLLM("DIGITAL_BANKING"))
    assert r.needs_human and "prompt injection" in r.needs_human_reasons[-1]
    assert r.injection_phrases
    # Amounts are only ever *read* from the text as strings; nothing here computes money.
    assert "Rs 5,00,000" in r.amounts and not hasattr(r, "refund")


def test_llm_category_must_be_an_rbi_category() -> None:
    schema = second_opinion_schema()
    assert set(rbi_categories()) >= {"DIGITAL_BANKING", "ATM_DEBIT_CARD", "CHARGES"}
    with pytest.raises(ValueError):
        schema.model_validate({"rbi_category": "Checking or savings account", "reason": "x"})
    with pytest.raises(ValueError):
        schema.model_validate({"rbi_category": "DIGITAL_BANKING", "reason": "x" * 401})
