"""The LangGraph flow with fakes and an in-memory checkpointer: routing, pause and resume."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from riq_pipeline.dedup import CaseRef
from riq_pipeline.draft import Draft
from riq_pipeline.graph import PipelineDeps, build_graph, thread
from riq_pipeline.llm import ManualReplyNeeded
from riq_pipeline.ml_client import ModelPrediction, ModelScore
from riq_pipeline.money import IST
from riq_pipeline.rbi_clauses import load_clauses
from riq_pipeline.redact import redact

from tests.fakes import FakeBank, account, customer, txn
from tests.fixtures import complaint

UPI_REF = "UPI684866618892"


class FakeML:
    def __init__(self, category: str = "DIGITAL_BANKING", confidence: float = 0.95) -> None:
        self.category, self.confidence = category, confidence

    def classify(self, text):
        return ModelPrediction(product="Money transfer, virtual currency, or money service",
                               rbi_category=self.category, confidence=self.confidence,
                               top=[ModelScore(product="x", rbi_category=self.category, probability=0.9)])

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]

    def rerank(self, query, passages):
        return [5.0 if "UPI" in p else 0.0 for p in passages]


class FakeStore:
    def clauses(self, rules):
        return [c for c in load_clauses() if c.rule in rules]

    def nearest(self, vector, rules, limit):
        return [c.id for c in self.clauses(rules)][:limit]


GOOD = Draft(
    body=("Dear Customer, your UPI payment of 20 November 2026 was debited but not credited and was not "
          "reversed by 21 November 2026. We will credit Rs 12,000.00 plus compensation of Rs 700.00, a total "
          "of Rs 12,700.00, by 29 November 2026. If you are not satisfied you may escalate to the RBI Ombudsman."),
    citations=["TAT2019-UPI-4A"], resolution_steps=["Credit the customer."], deadline=date(2026, 11, 29))


class DraftLLM:
    name = "fake"

    def __init__(self, answer=GOOD) -> None:
        self.answer = answer

    def ask(self, system, text, schema, context=""):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def bank(status: str = "pending") -> FakeBank:
    t = txn(305, "UPI", "12000.00", status=status, ref=UPI_REF,
            at=datetime(2026, 11, 20, 14, 5, tzinfo=IST))
    return FakeBank([customer(201, [account(305)])], [t])


def make(llm=None, ml=None, the_bank=None, earlier=()):
    events: list[tuple[str, str, dict]] = []

    @contextmanager
    def store():
        yield FakeStore()

    deps = PipelineDeps(bank=the_bank or bank(), ml=ml or FakeML(), llm=llm or DraftLLM(),
                        chunk_store=store, earlier_cases=lambda cid, case_id: list(earlier),
                        record=lambda case_id, action, changes: events.append((case_id, action, changes)))
    return build_graph(deps, InMemorySaver()), events


def start(graph, case_id: str = "RIQ-1", text: str | None = None, txn_ref: str | None = UPI_REF):
    state = {"case_id": case_id, "customer_id": 201, "txn_ref": txn_ref,
             "text": redact(text or complaint("upi_test_customer")["text"]).text,
             "created_at": "2026-11-28T10:00:00+05:30", "needs_human_reasons": []}
    return graph.invoke(state, thread(case_id))


@pytest.fixture(autouse=True)
def as_of(monkeypatch):
    monkeypatch.setenv("VERIFY_AS_OF_DATE", "2026-11-28")


def test_happy_path_pauses_at_await_approval_with_facts_and_draft() -> None:
    graph, events = make()
    out = start(graph)
    assert out["status"] == "awaiting_approval" and "__interrupt__" in out
    assert out["verified"]["refund"] == "12000.00" and out["verified"]["compensation"] == "700.00"
    assert out["draft"]["status"] == "drafted" and out["retrieval"]["clauses"][0]["id"] == "TAT2019-UPI-4A"
    assert out["urgency"]["level"] == "high"
    assert [a for _, a, _ in events] == ["classified", "deduplicated", "verified", "retrieved", "drafted",
                                         "awaiting_approval"]


def test_approve_resumes_the_same_thread_and_finalises() -> None:
    graph, events = make()
    start(graph)
    out = graph.invoke(Command(resume={"action": "approve", "by": "asha"}), thread("RIQ-1"))
    assert out["status"] == "approved" and out["decision"]["by"] == "asha"
    assert events[-1][1] == "approved"


@pytest.mark.parametrize(("setup", "reason"), [
    ({"the_bank": bank("success")}, "not verified"),
    ({"llm": DraftLLM(ManualReplyNeeded(["qwen down", "gpt-oss down"]))}, "needs manual reply"),
    ({"earlier": [CaseRef(case_id="RIQ-0", customer_id=201, txn_refs=[UPI_REF],
                          created_at=datetime(2026, 11, 27, tzinfo=IST))]}, "exact duplicate of RIQ-0"),
])
def test_problem_cases_route_to_needs_human(setup: dict, reason: str) -> None:
    graph, _ = make(**setup)
    out = start(graph)
    assert out["status"] == "needs_human"
    assert any(reason in r for r in out["needs_human_reasons"]), out["needs_human_reasons"]


def test_prompt_injection_routes_to_needs_human_before_any_draft() -> None:
    graph, events = make()
    out = start(graph, text=complaint("prompt_injection")["text"])
    assert out["status"] == "needs_human" and "draft" not in out
    assert "prompt injection" in " ".join(out["needs_human_reasons"])
    assert "drafted" not in [a for _, a, _ in events]


def test_needs_human_case_can_be_escalated() -> None:
    graph, _ = make(the_bank=bank("success"))
    start(graph)
    out = graph.invoke(Command(resume={"action": "escalate", "by": "asha", "note": "call customer"}),
                       thread("RIQ-1"))
    assert out["status"] == "escalated"


@pytest.mark.parametrize(("created_at", "expected"), [
    ("2026-11-27T10:00:00+05:30", ["RBC2025-63-2"]),                    # inside 30 days on 28 Nov
    ("2026-10-01T10:00:00+05:30", ["CARDS2025-85", "RBC2025-63-2"]),    # deadline was 31 Oct
])
def test_card_charged_twice_gets_cards_85_only_when_the_complaint_is_overdue(created_at, expected) -> None:
    first = txn(305, "CARD", "1499.00", at=datetime(2026, 9, 20, 14, 5, tzinfo=IST), counterparty="Acme Ltd")
    second = txn(305, "CARD", "1499.00", at=datetime(2026, 9, 20, 14, 7, tzinfo=IST), counterparty="Acme Ltd")
    graph, _ = make(the_bank=FakeBank([customer(201, [account(305)])], [first, second]),
                    ml=FakeML("ATM_DEBIT_CARD"), llm=DraftLLM(ManualReplyNeeded(["no model in this test"])))
    state = {"case_id": "RIQ-1", "customer_id": 201, "txn_ref": second.txn_ref, "created_at": created_at,
             "text": redact("My debit card was charged twice at Acme Ltd. Please refund.").text,
             "needs_human_reasons": []}
    out = graph.invoke(state, thread("RIQ-1"))
    assert out["verified"]["mistake_type"] == "CARD_DUPLICATE"
    assert sorted(c["id"] for c in out["retrieval"]["clauses"]) == expected


def test_graph_has_the_planned_nodes() -> None:
    graph, _ = make()
    assert {"classify", "dedup", "verify", "retrieve", "draft", "await_approval", "needs_human", "human_gate",
            "finalise"} <= set(graph.get_graph().nodes)
