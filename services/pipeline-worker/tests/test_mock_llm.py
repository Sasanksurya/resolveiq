from __future__ import annotations

import pytest
from riq_pipeline.classify import second_opinion_schema
from riq_pipeline.draft import draft_reply
from riq_pipeline.llm import LLMChain, LLMFailed
from riq_pipeline.mock_llm import MockLLM

from tests.test_draft import RETRIEVAL, TEXT, VERIFIED


def test_mock_draft_passes_the_real_guardrails() -> None:
    r = draft_reply(VERIFIED, RETRIEVAL, TEXT, MockLLM())
    assert r.status == "drafted", r.guardrail_errors
    assert "Rs 12,700.00" in r.draft.body and r.draft.deadline.isoformat() == "2026-11-29"
    assert r.draft.citations == ["TAT2019-UPI-4A", "IOS2021-ESCALATION"]


def test_mock_second_opinion_is_a_keyword_match() -> None:
    opinion = MockLLM().ask("s", TEXT, second_opinion_schema())
    assert opinion.rbi_category == "DIGITAL_BANKING" and opinion.claimed_issue is None


def test_mock_refuses_other_schemas() -> None:
    from riq_pipeline.draft import Draft

    with pytest.raises(LLMFailed):
        MockLLM().ask("s", TEXT, Draft)  # no FACTS in the context


def test_llm_provider_mock_needs_no_api_key(monkeypatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("GROQ_API_KEY", "")
    chain = LLMChain.from_env()
    assert chain.name == "mock-llm"
