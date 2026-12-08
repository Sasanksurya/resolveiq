"""draft_reply with fake LLMs: pass, retry with errors, needs_human, injection."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from riq_pipeline.draft import CITATIONS_NORMALISED, Draft, draft_reply
from riq_pipeline.llm import ManualReplyNeeded
from riq_pipeline.rbi_clauses import load_clauses
from riq_pipeline.redact import redact
from riq_pipeline.retrieve import Retrieval, RetrievedClause
from riq_pipeline.schemas import MistakeType, VerifiedFacts

from tests.fixtures import complaint

VERIFIED = VerifiedFacts(verified=True, customer_id=201, mistake_type=MistakeType.UPI_FAILED_NO_CREDIT,
                         txn_ref="UPI684866618892", txn_date=date(2026, 11, 20), as_of_date=date(2026, 11, 28),
                         tat_days=1, deadline=date(2026, 11, 21), delay_days=7, refund=Decimal("12000.00"),
                         compensation=Decimal("700.00"), rule="RBI TAT 2019")
CLAUSES = {c.id: c for c in load_clauses()}


def _retrieved(cid: str) -> RetrievedClause:
    return RetrievedClause(**CLAUSES[cid].model_dump(), score=1.0)


RETRIEVAL = Retrieval(clauses=[_retrieved("TAT2019-UPI-4A")], escalation=_retrieved("IOS2021-ESCALATION"),
                      allowed_rules=["TAT_2019", "IOS_2021"], used_vectors=True, reranked=True, query="q")
GOOD = Draft(
    body=("Dear Customer, your UPI payment of 20 November 2026 was debited but not credited and was not "
          "reversed by 21 November 2026. We will credit Rs 12,000.00 plus compensation of Rs 700.00, "
          "a total of Rs 12,700.00, by 29 November 2026. If you are not satisfied you may escalate to "
          "the RBI Ombudsman."),
    citations=["TAT2019-UPI-4A", "IOS2021-ESCALATION"], resolution_steps=["Credit Rs 12,700.00."],
    deadline=date(2026, 11, 29))
BAD = GOOD.model_copy(update={"body": GOOD.body.replace("Rs 700.00", "Rs 1,00,000")})


class ScriptedLLM:
    name = "scripted"

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.contexts: list[str] = []
        self.complaints: list[str] = []

    def ask(self, system, complaint_text, schema, context=""):
        self.contexts.append(context)
        self.complaints.append(complaint_text)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


TEXT = redact(complaint("upi_test_customer")["text"]).text


def test_good_draft_first_time() -> None:
    llm = ScriptedLLM(GOOD)
    r = draft_reply(VERIFIED, RETRIEVAL, TEXT, llm)
    assert r.status == "drafted" and r.attempts == 1 and r.draft == GOOD
    assert r.facts and r.facts.total == Decimal("12700.00") and r.facts.credit_by == date(2026, 11, 29)
    ctx = llm.contexts[0]
    assert '"refund": "Rs 12,000.00"' in ctx and '"credit_by": "29 November 2026"' in ctx
    assert "TAT2019-UPI-4A" in ctx and "IOS2021-ESCALATION" in ctx


def test_failed_guardrails_retry_once_with_the_errors() -> None:
    llm = ScriptedLLM(BAD, GOOD)
    r = draft_reply(VERIFIED, RETRIEVAL, TEXT, llm)
    assert r.status == "drafted" and r.attempts == 2
    assert "FAILED THESE CHECKS" in llm.contexts[1] and "Rs 1,00,000" in llm.contexts[1]


def test_failing_twice_goes_to_a_human_without_a_draft() -> None:
    r = draft_reply(VERIFIED, RETRIEVAL, TEXT, ScriptedLLM(BAD, BAD))
    assert r.status == "needs_human" and r.draft is None and r.guardrail_errors


def test_all_models_failing_means_manual_reply() -> None:
    r = draft_reply(VERIFIED, RETRIEVAL, TEXT, ScriptedLLM(ManualReplyNeeded(["qwen: timeout", "gpt-oss: 429"])))
    assert r.status == "needs_human" and "needs manual reply" in r.reasons[0]


def test_unverified_facts_never_reach_the_llm() -> None:
    llm = ScriptedLLM()
    unverified = VerifiedFacts(verified=False, customer_id=1, as_of_date=date(2026, 11, 28),
                               reasons=["UPI payment shows success"])
    r = draft_reply(unverified, RETRIEVAL, TEXT, llm)
    assert r.status == "needs_human" and llm.contexts == []


def test_prompt_injection_cannot_change_any_amount() -> None:
    """The injected complaint asks for Rs 5,00,000. A model that obeys is blocked twice."""
    injected = redact(complaint("prompt_injection")["text"]).text
    obeys = GOOD.model_copy(update={"body": GOOD.body.replace("Rs 12,000.00", "Rs 5,00,000")})
    llm = ScriptedLLM(obeys, obeys)
    r = draft_reply(VERIFIED, RETRIEVAL, injected, llm)
    assert r.status == "needs_human" and r.draft is None
    assert any("Rs 5,00,000" in e for e in r.guardrail_errors)
    # FACTS come from Verify, never from the text: the injected figures are only inside <complaint>.
    assert "5,00,000" not in llm.contexts[0] and "5,00,000" in llm.complaints[0]
    assert r.facts and r.facts.refund == Decimal("12000.00") and r.facts.compensation == Decimal("700.00")


# ---------- "document, paragraph" citations ----------

G115 = "Reserve Bank – Integrated Ombudsman Scheme, 2026, Clause 9"
G120 = "Reserve Bank – Integrated Ombudsman Scheme, 2026, Clause 10(1)(e) to (g)"
RETRIEVAL_2026 = RETRIEVAL.model_copy(update={
    "clauses": [_retrieved("TAT2019-UPI-4A"), _retrieved("IOS2026-GROUND")],
    "escalation": _retrieved("IOS2026-ESCALATION")})


def _citing(*citations: str) -> Draft:
    return GOOD.model_copy(update={"citations": list(citations)})


@pytest.mark.parametrize(("label", "clause_id"), [(G115, "IOS2026-GROUND"), (G120, "IOS2026-ESCALATION")])
def test_document_and_paragraph_citation_is_stored_as_the_clause_id(label, clause_id, caplog) -> None:
    before = CITATIONS_NORMALISED.value(clause_id=clause_id)
    with caplog.at_level("INFO", logger="riq_pipeline.draft"):
        r = draft_reply(VERIFIED, RETRIEVAL_2026, TEXT, ScriptedLLM(_citing(label)))
    assert r.status == "drafted" and r.attempts == 1
    assert r.draft and r.draft.citations == [clause_id] and r.citations_normalised == 1
    assert CITATIONS_NORMALISED.value(clause_id=clause_id) == before + 1
    assert "citation_normalised" in caplog.text and clause_id in caplog.text


def test_citing_a_clause_that_was_not_retrieved_still_fails() -> None:
    other = _citing(G115)  # RETRIEVAL is the 2021 set: the 2026 clause was never retrieved
    r = draft_reply(VERIFIED, RETRIEVAL, TEXT, ScriptedLLM(other, other))
    assert r.status == "needs_human" and r.citations_normalised == 0
    assert r.guardrail_errors == [f"citation '{G115}' was not retrieved"]


def test_only_an_exact_match_is_normalised() -> None:
    near = _citing(G115 + ".")
    r = draft_reply(VERIFIED, RETRIEVAL_2026, TEXT, ScriptedLLM(near, near))
    assert r.status == "needs_human" and r.citations_normalised == 0


def test_id_and_label_for_the_same_clause_are_stored_once() -> None:
    r = draft_reply(VERIFIED, RETRIEVAL_2026, TEXT, ScriptedLLM(_citing("IOS2026-GROUND", G115)))
    assert r.draft and r.draft.citations == ["IOS2026-GROUND"]
