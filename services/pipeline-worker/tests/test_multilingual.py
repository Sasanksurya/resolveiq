"""Responsible-AI check across languages: Hinglish (hi-en) and Telugu-English (te-en) complaints
go through classify() and fact extraction the same way English ones do.

Cases: every `regional_language` case in eval/golden/golden.jsonl (15 hi-en, 15 te-en) plus a few
hand-written ones (Telugu script, mixed scripts). No live LLM: MockLLM answers the second opinion.
What is checked is what code owns: the keyword category and mistake type, transaction refs,
amounts, dates and redaction. The LLM's category is not compared (the mock is keyword-based).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from riq_pipeline.classify import classify
from riq_pipeline.dedup_facts import extract_amounts, extract_dates, extract_facts, extract_identifiers
from riq_pipeline.ml_client import MLServiceError
from riq_pipeline.mock_llm import MockLLM
from riq_pipeline.redact import redact

from tests.test_classify import FakeML, prediction

GOLDEN = Path(__file__).resolve().parents[3] / "eval" / "golden" / "golden.jsonl"
REGIONAL = [r for r in map(json.loads, GOLDEN.read_text(encoding="utf-8").splitlines())
            if r["language"] in {"hi-en", "te-en"}]
WITH_MISTAKE = [r for r in REGIONAL if r["expected"]["mistake_type"]]


def ids(rows: list[dict]) -> list[str]:
    return [f"{r['id']}-{r['language']}" for r in rows]


def test_golden_has_both_languages() -> None:
    langs = {r["language"] for r in WITH_MISTAKE}
    assert langs == {"hi-en", "te-en"} and len([r for r in REGIONAL if r["language"] == "te-en"]) == 15


@pytest.mark.parametrize("case", WITH_MISTAKE, ids=ids(WITH_MISTAKE))
@pytest.mark.parametrize("ml", ["down", "disagrees"])
def test_classify_finds_category_and_mistake(case: dict, ml: str) -> None:
    model = FakeML(MLServiceError("down")) if ml == "down" else FakeML(prediction("DEPOSIT_ACCOUNTS", 0.95))
    text = redact(case["text"]).text
    c = classify(text, model, MockLLM(), 0.75)  # type: ignore[arg-type]
    e = case["expected"]
    assert c.hint_category == e["rbi_category"], c.hint_terms
    assert c.claimed_issue is not None and c.claimed_issue.name == e["mistake_type"]
    if ml == "disagrees":  # the English classifier is overruled by the keywords → second opinion asked
        assert c.second_opinion_asked and any("keywords" in w for w in c.second_opinion_reasons)
    if e["txn_ref"] and e["txn_ref"] in case["text"]:
        assert e["txn_ref"] in c.txn_refs


@pytest.mark.parametrize("case", WITH_MISTAKE, ids=ids(WITH_MISTAKE))
def test_fact_extraction(case: dict) -> None:
    e, text = case["expected"], case["text"]
    assert e["refund"] in extract_amounts(text)
    assert len(extract_dates(text)) == 1
    assert not extract_facts(text).empty


@pytest.mark.parametrize("case", [r for r in REGIONAL if r["expected"]["pii_values"]],
                         ids=ids([r for r in REGIONAL if r["expected"]["pii_values"]]))
def test_pii_is_redacted_before_the_llm(case: dict) -> None:
    llm = MockLLM()
    seen: list[str] = []
    original = llm._answer
    llm._answer = lambda complaint, schema, context: (seen.append(str(complaint)), original(complaint, schema, context))[1]  # type: ignore[method-assign]
    classify(redact(case["text"]).text, FakeML(prediction("DEPOSIT_ACCOUNTS", 0.95)), llm, 0.75)  # type: ignore[arg-type]
    assert seen, "second opinion not asked"
    for value in case["expected"]["pii_values"]:
        assert value not in seen[0]


HAND_WRITTEN = [
    # (text, category, mistake, amount, date)
    ("Nenu 05/11/2026 na mana ATM lo Rs 3,000 teesanu, dabbulu raaledu kani account lo debit ayyindi.",
     "ATM_DEBIT_CARD", "ATM_NOT_DISPENSED", "3000.00", "2026-11-05"),
    ("12 Nov 2026 na credit card tho Rs 2,499 pay chesanu, rendu saarlu charge chesaru.",
     "CREDIT_CARD", "CARD_DUPLICATE", "2499.00", "2026-11-12"),
    ("Maine 3 Nov 2026 ko GPay se Rs 1,250 bheje, abhi tak credit nahi mila, payment failed dikha raha hai.",
     "DIGITAL_BANKING", "UPI_FAILED_NO_CREDIT", "1250.00", "2026-11-03"),
]


@pytest.mark.parametrize(("text", "category", "mistake", "amount", "day"), HAND_WRITTEN)
def test_hand_written_code_mixed(text: str, category: str, mistake: str, amount: str, day: str) -> None:
    c = classify(redact(text).text, FakeML(MLServiceError("down")), MockLLM(), 0.75)  # type: ignore[arg-type]
    assert (c.hint_category, c.claimed_issue and c.claimed_issue.name) == (category, mistake)
    assert extract_amounts(text) == [amount] and extract_dates(text) == [day]


def test_telugu_script_keeps_facts_and_asks_for_a_second_opinion() -> None:
    """Native Telugu script: keyword rules are Latin-only, so no claimed mistake is set (a human /
    the LLM decides), but the code still extracts the amount, date and UPI id."""
    text = "20/11/2026 న UPI ద్వారా Rs 4,500 ravi.k@okicici కి పంపాను, డబ్బులు రాలేదు. Ref UPI123456789012"
    c = classify(redact(text).text, FakeML(prediction("DEPOSIT_ACCOUNTS", 0.95)), MockLLM(), 0.75)  # type: ignore[arg-type]
    assert c.hint_category == "DIGITAL_BANKING" and c.second_opinion_asked
    assert "UPI123456789012" in c.txn_refs
    assert extract_amounts(text) == ["4500.00"] and extract_dates(text) == ["2026-11-20"]
    assert ("upi", "ravi.k@okicici") in extract_identifiers(text)
