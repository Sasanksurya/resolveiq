"""The ResolveIQ pipeline as a LangGraph graph.

    classify -> dedup -> verify -> retrieve -> draft -> await_approval --+
         \\          \\        \\                   \\                      +--> human_gate -> finalise
          +----------+--------+--------------------+--> needs_human ----+

The complaint is redacted BEFORE the graph starts (the caller does it), so the
checkpointer only ever stores redacted text. `await_approval` and `needs_human`
set the status, then `human_gate` pauses with interrupt(); a human decision resumes the same thread
(thread_id = case_id), even days later with a Postgres checkpointer.

The graph does not touch the database itself. Every step calls deps.record(...),
and the caller (the gateway) persists case columns and audit rows.
State values are plain JSON so any checkpointer can store them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from riq_pipeline import signals
from riq_pipeline.bank_client import BankUnavailable
from riq_pipeline.classify import Classification, classify
from riq_pipeline.dedup import CaseRef, find_duplicates
from riq_pipeline.dedup_facts import DedupFacts, extract_facts
from riq_pipeline.draft import draft_reply
from riq_pipeline.llm import StructuredLLM
from riq_pipeline.ml_client import MLClient, MLServiceError
from riq_pipeline.redact import RedactedText
from riq_pipeline.retrieve import ChunkStore, Retrieval, retrieve
from riq_pipeline.schemas import MistakeType, VerifiedFacts
from riq_pipeline.verify import verify

Status = Literal["processing", "awaiting_approval", "needs_human", "approved", "edited_and_approved",
                 "escalated"]
Action = Literal["approve", "edit", "escalate"]
FINAL_STATUS: dict[str, Status] = {"approve": "approved", "edit": "edited_and_approved",
                                   "escalate": "escalated"}


class CaseState(TypedDict, total=False):
    case_id: str
    customer_id: int
    txn_ref: str | None
    text: str                      # redacted complaint text
    dedup_facts: dict              # DedupFacts from the RAW text at intake (ids hashed)
    created_at: str                # ISO timestamp
    status: Status
    classification: dict
    dedup: dict
    verified: dict
    urgency: dict
    retrieval: dict
    draft: dict
    needs_human_reasons: list[str]
    decision: dict                 # {action, by, body?, note?}


class Recorder(Protocol):
    def __call__(self, case_id: str, action: str, changes: dict[str, Any]) -> None: ...


@dataclass
class PipelineDeps:
    bank: Any                      # BankClient (or a fake with the same methods)
    ml: MLClient
    llm: StructuredLLM
    chunk_store: Callable[[], AbstractContextManager[ChunkStore]]
    earlier_cases: Callable[[int, str], list[CaseRef]]
    record: Recorder


def _reasons(state: CaseState, *new: str) -> list[str]:
    return [*state.get("needs_human_reasons", []), *new]


def build_graph(deps: PipelineDeps, checkpointer=None):
    def classify_node(state: CaseState) -> CaseState:
        result = classify(RedactedText(state["text"]), deps.ml, deps.llm)
        refs = list(dict.fromkeys(([state["txn_ref"]] if state.get("txn_ref") else []) + result.txn_refs))
        deps.record(state["case_id"], "classified", {
            "status": "processing", "classification": result.model_dump(mode="json"),
            "rbi_category": result.rbi_category, "urgency": result.urgency, "txn_refs": refs})
        update: CaseState = {"status": "processing", "classification": result.model_dump(mode="json")}
        if result.needs_human:
            update["needs_human_reasons"] = _reasons(state, *result.needs_human_reasons)
        return update

    def dedup_node(state: CaseState) -> CaseState:
        cls = Classification.model_validate(state["classification"])
        refs = list(dict.fromkeys(([state["txn_ref"]] if state.get("txn_ref") else []) + cls.txn_refs))
        try:
            embedding = deps.ml.embed([state["text"]])[0]
        except MLServiceError:
            embedding = None  # exact-duplicate check still runs
        new = CaseRef(case_id=state["case_id"], customer_id=state["customer_id"], txn_refs=refs,
                      created_at=datetime.fromisoformat(state["created_at"]), embedding=embedding,
                      facts=_facts(state))
        result = find_duplicates(new, deps.earlier_cases(state["customer_id"], state["case_id"]))
        deps.record(state["case_id"], "deduplicated", {"dedup": result.model_dump(mode="json"),
                                                       "embedding": embedding,
                                                       "dedup_facts": new.facts.model_dump() if new.facts else None})
        update: CaseState = {"dedup": result.model_dump(mode="json")}
        if result.status == "exact_duplicate":
            update["needs_human_reasons"] = _reasons(state, f"exact duplicate of {result.duplicate_of}")
        return update

    def verify_node(state: CaseState) -> CaseState:
        cls = Classification.model_validate(state["classification"])
        ref = state.get("txn_ref") or (cls.txn_refs[0] if cls.txn_refs else None)
        try:
            facts = verify(deps.bank, state["customer_id"], ref, cls.claimed_issue)
        except BankUnavailable as exc:
            deps.record(state["case_id"], "verify_failed", {})
            return {"needs_human_reasons": _reasons(state, f"bank unavailable: {exc}")}
        level = signals.urgency(state["text"], facts.delay_days if facts.verified else None)
        urgency = {"level": level.level, "reasons": list(level.reasons)}
        deps.record(state["case_id"], "verified", {"verified": facts.model_dump(mode="json"),
                                                   "urgency": level.level})
        update: CaseState = {"verified": facts.model_dump(mode="json"), "urgency": urgency}
        if not facts.verified:
            update["needs_human_reasons"] = _reasons(state, *[f"not verified: {r}" for r in facts.reasons])
        return update

    def retrieve_node(state: CaseState) -> CaseState:
        cls = Classification.model_validate(state["classification"])
        facts = VerifiedFacts.model_validate(state["verified"])
        claimed = facts.mistake_type or cls.claimed_issue
        with deps.chunk_store() as store:
            found = retrieve(state["text"], cls.rbi_category, MistakeType(claimed) if claimed else None,
                             store, deps.ml, datetime.fromisoformat(state["created_at"]), facts=facts)
        deps.record(state["case_id"], "retrieved", {"retrieval": found.model_dump(mode="json")})
        return {"retrieval": found.model_dump(mode="json")}

    def draft_node(state: CaseState) -> CaseState:
        result = draft_reply(VerifiedFacts.model_validate(state["verified"]),
                             Retrieval.model_validate(state["retrieval"]), RedactedText(state["text"]), deps.llm)
        deps.record(state["case_id"], "drafted", {"draft": result.model_dump(mode="json")})
        update: CaseState = {"draft": result.model_dump(mode="json")}
        if result.status != "drafted":
            update["needs_human_reasons"] = _reasons(state, *result.reasons, *result.guardrail_errors)
        return update

    def set_status(status: Status) -> Callable[[CaseState], CaseState]:
        def node(state: CaseState) -> CaseState:
            deps.record(state["case_id"], status, {"status": status,
                                                   "needs_human_reasons": state.get("needs_human_reasons", [])})
            return {"status": status}
        return node

    def human_gate(state: CaseState) -> CaseState:
        # Pauses here. On resume LangGraph re-runs this node from the top, so it does nothing else.
        decision = interrupt({"case_id": state["case_id"], "status": state["status"]})
        return {"decision": decision}

    def finalise_node(state: CaseState) -> CaseState:
        decision = state["decision"]
        status = FINAL_STATUS[decision["action"]]
        deps.record(state["case_id"], status, {"status": status, "decision": decision})
        return {"status": status}

    def route(next_node: str) -> Callable[[CaseState], str]:
        return lambda state: "needs_human" if state.get("needs_human_reasons") else next_node

    g = StateGraph(CaseState)
    g.add_node("classify", classify_node)
    g.add_node("dedup", dedup_node)
    g.add_node("verify", verify_node)
    g.add_node("retrieve", retrieve_node)
    g.add_node("draft", draft_node)
    g.add_node("await_approval", set_status("awaiting_approval"))
    g.add_node("needs_human", set_status("needs_human"))
    g.add_node("human_gate", human_gate)
    g.add_node("finalise", finalise_node)
    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", route("dedup"), ["dedup", "needs_human"])
    g.add_conditional_edges("dedup", route("verify"), ["verify", "needs_human"])
    g.add_conditional_edges("verify", route("retrieve"), ["retrieve", "needs_human"])
    g.add_edge("retrieve", "draft")
    g.add_conditional_edges("draft", route("await_approval"), ["await_approval", "needs_human"])
    g.add_edge("await_approval", "human_gate")
    g.add_edge("needs_human", "human_gate")
    g.add_edge("human_gate", "finalise")
    g.add_edge("finalise", END)
    return g.compile(checkpointer=checkpointer)


def thread(case_id: str) -> dict:
    return {"configurable": {"thread_id": case_id}}


def iter_nodes(graph) -> Iterator[str]:
    yield from graph.get_graph().nodes


def _facts(state: CaseState) -> DedupFacts:
    """Facts from intake (raw text, ids hashed); else from the redacted text (masked ids are lost)."""
    if state.get("dedup_facts"):
        return DedupFacts.model_validate(state["dedup_facts"])
    return extract_facts(state["text"])
