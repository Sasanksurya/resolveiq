"""Draft the reply. The LLM writes words only; every number and date comes from code.

Input: Verify's facts (computed refund, compensation, deadlines), the retrieved
RBI clauses, and the redacted complaint (as delimited data). Output: a Pydantic
Draft, checked by guardrails.py. On failure the LLM gets one retry with the list
of problems; if it fails again, or every model in the chain fails, the case goes
to a human with no draft.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from riq_pipeline import guardrails, money
from riq_pipeline.guardrails import DraftFacts
from riq_pipeline.llm import LLMFailed, StructuredLLM
from riq_pipeline.prompts import load as load_prompt
from riq_pipeline.redact import RedactedText
from riq_pipeline.retrieve import Retrieval, RetrievedClause
from riq_pipeline.schemas import VerifiedFacts


class Draft(BaseModel):
    body: str = Field(min_length=50, max_length=2500)
    citations: list[str] = Field(min_length=1, max_length=5)
    resolution_steps: list[str] = Field(min_length=1, max_length=6)
    deadline: date


class DraftResult(BaseModel):
    status: Literal["drafted", "needs_human"]
    draft: Draft | None = None
    facts: DraftFacts | None = None
    model: str | None = None
    prompt: str | None = None              # e.g. "draft_reply@v1": which prompt version wrote it
    usage: dict | None = None              # tokens of the accepted answer {"in": .., "out": .., "estimated": ..}
    attempts: int = 0
    guardrail_errors: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


DRAFT_PROMPT = load_prompt("draft_reply")
SYSTEM = DRAFT_PROMPT.render()  # config/prompts/draft_reply.md (versioned; see prompts.py)


def build_facts(verified: VerifiedFacts) -> DraftFacts:
    assert verified.verified and verified.txn_ref and verified.txn_date
    return DraftFacts(
        txn_ref=verified.txn_ref, refund=verified.refund, compensation=verified.compensation,
        total=money.to_money(verified.refund + verified.compensation), txn_date=verified.txn_date,
        rbi_deadline=verified.deadline, delay_days=verified.delay_days, tat_days=verified.tat_days,
        as_of=verified.as_of_date, credit_by=money.credit_by(verified.as_of_date),
    )


def _rupees(value) -> str:
    return f"Rs {value:,.2f}"


def _long_date(d: date | None) -> str | None:
    return f"{d.day} {d:%B %Y}" if d else None


def context(verified: VerifiedFacts, facts: DraftFacts, clauses: list[RetrievedClause]) -> str:
    fact_view = {
        "mistake_type": verified.mistake_type.value if verified.mistake_type else None,
        "transaction_ref": facts.txn_ref,
        "transaction_date": _long_date(facts.txn_date),
        "refund": _rupees(facts.refund),
        "compensation": _rupees(facts.compensation),
        "total_to_credit": _rupees(facts.total),
        "rbi_reversal_deadline": _long_date(facts.rbi_deadline),
        "days_late": facts.delay_days,
        "credit_by": _long_date(facts.credit_by),
        "bank_rule": verified.rule,
    }
    clause_view = [{"id": c.id, "document": c.doc_title, "paragraph": c.para, "verbatim": c.verbatim,
                    "text": c.text} for c in clauses]
    return (f"FACTS (computed by the bank's systems):\n{json.dumps(fact_view, indent=1, ensure_ascii=False)}"
            f"\n\nCLAUSES:\n{json.dumps(clause_view, indent=1, ensure_ascii=False)}")


def draft_reply(verified: VerifiedFacts, retrieval: Retrieval, complaint: RedactedText,
                llm: StructuredLLM) -> DraftResult:
    if not verified.verified:
        return DraftResult(status="needs_human", reasons=["facts not verified: " + "; ".join(verified.reasons)])
    facts = build_facts(verified)
    clauses = retrieval.clauses + ([retrieval.escalation] if retrieval.escalation else [])
    base_context = context(verified, facts, clauses)
    errors: list[str] = []
    for attempt in (1, 2):
        extra = ("" if attempt == 1 else "\n\nYOUR PREVIOUS DRAFT FAILED THESE CHECKS; fix all of them:\n- "
                 + "\n- ".join(errors))
        try:
            draft = llm.ask(SYSTEM, complaint, Draft, base_context + extra)
        except LLMFailed as exc:  # ManualReplyNeeded from a chain, or one model failing
            return DraftResult(status="needs_human", facts=facts, attempts=attempt, prompt=DRAFT_PROMPT.tag,
                               reasons=[f"needs manual reply: {exc}"])
        errors = guardrails.check([draft.body, *draft.resolution_steps], draft.citations, draft.deadline,
                                  facts, retrieval.ids, [c.text for c in clauses])
        if not errors:
            return DraftResult(status="drafted", draft=draft, facts=facts, attempts=attempt,
                               model=getattr(llm, "last_model", None) or getattr(llm, "name", None),
                               prompt=DRAFT_PROMPT.tag, usage=getattr(llm, "last_usage", None))
    return DraftResult(status="needs_human", facts=facts, attempts=2, guardrail_errors=errors, prompt=DRAFT_PROMPT.tag,
                       reasons=["draft failed guardrails twice"])
