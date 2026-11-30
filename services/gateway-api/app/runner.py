"""Runs the LangGraph pipeline for a case and resumes it on an analyst's decision."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from langgraph.types import Command
from riq_pipeline.graph import PipelineDeps, build_graph, thread
from riq_pipeline.retrieve import PgChunkStore

from app.db import CaseRepo

log = logging.getLogger(__name__)


class NotWaiting(Exception):
    """The case is not paused for a decision (still processing, or already decided)."""


class Pipeline:
    def __init__(self, repo: CaseRepo, bank, ml, llm, checkpointer) -> None:
        self.repo = repo

        @contextmanager
        def chunk_store() -> Iterator[PgChunkStore]:
            with repo.pool.connection() as conn:
                yield PgChunkStore(conn)

        deps = PipelineDeps(bank=bank, ml=ml, llm=llm, chunk_store=chunk_store,
                            earlier_cases=repo.earlier_cases, record=repo.record)
        self.graph = build_graph(deps, checkpointer)

    def start(self, case_id: str, customer_id: int, txn_ref: str | None, redacted_text: str,
              created_at: str, dedup_facts: dict | None = None) -> None:
        """Run until the graph pauses for a human. Never raises: a crash lands in needs_human."""
        state = {"case_id": case_id, "customer_id": customer_id, "txn_ref": txn_ref, "text": redacted_text,
                 "created_at": created_at, "needs_human_reasons": []}
        if dedup_facts:
            state["dedup_facts"] = dedup_facts
        try:
            self.graph.invoke(state, thread(case_id))
        except Exception as exc:  # noqa: BLE001 - any failure must reach a human, not vanish
            log.exception("pipeline failed for %s", case_id)
            self.repo.record(case_id, "pipeline_failed", {
                "status": "needs_human",
                "needs_human_reasons": [f"pipeline error: {type(exc).__name__}"]})

    def waiting(self, case_id: str) -> bool:
        return "human_gate" in self.graph.get_state(thread(case_id)).next

    def decide(self, case_id: str, decision: dict) -> None:
        """Resume the paused graph with the decision. A crashed run can still be escalated."""
        if self.waiting(case_id):
            self.graph.invoke(Command(resume=decision), thread(case_id))
            return
        if decision["action"] == "escalate":
            self.repo.record(case_id, "escalated", {"status": "escalated", "decision": decision})
            return
        raise NotWaiting(case_id)
