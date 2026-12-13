"""Runs the LangGraph pipeline for a case and resumes it on an analyst's decision."""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager

from langgraph.types import Command
from riq_pipeline.graph import PipelineDeps, build_graph, thread
from riq_pipeline.retrieve import PgChunkStore

from app.db import CaseRepo

log = logging.getLogger(__name__)


class NotWaiting(Exception):
    """The case is not paused for a decision (still processing, or already decided)."""


class RunQueue:
    """At most `workers` pipeline runs at once; the rest wait their turn, in filing order.

    A queue, not a semaphore around each background task: waiting tasks would each hold one
    of the threads that also serve requests. Nothing is dropped. A case still waiting when
    the process stops stays "received" in the database and is queued again at the next start.
    """

    def __init__(self, workers: int) -> None:
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="pipeline")

    def submit(self, fn: Callable, *args) -> None:
        run = contextvars.copy_context().run  # keeps the case's correlation id on its log lines
        self.pool.submit(run, fn, *args).add_done_callback(_log_failure)

    def close(self) -> None:
        """Finish the runs already started; leave the waiting ones for the next start."""
        self.pool.shutdown(wait=True, cancel_futures=True)


def _log_failure(run: Future) -> None:
    if not run.cancelled() and run.exception() is not None:
        log.error("queued pipeline run failed", exc_info=run.exception())


class Pipeline:
    def __init__(self, repo: CaseRepo, bank, ml, llm, checkpointer) -> None:
        self.repo = repo
        self.llm = llm  # also used by the case assistant

        @contextmanager
        def chunk_store() -> Iterator[PgChunkStore]:
            with repo.pool.connection() as conn:
                yield PgChunkStore(conn)

        deps = PipelineDeps(bank=bank, ml=ml, llm=llm, chunk_store=chunk_store,
                            earlier_cases=repo.earlier_cases, record=repo.record)
        self.graph = build_graph(deps, checkpointer)

    def run(self, case_id: str, customer_id: int, txn_ref: str | None, redacted_text: str,
            created_at: str, dedup_facts: dict | None = None) -> str:
        """Run the case until it pauses for a human. Raises on failure (the queue retries it).

        Safe to call again for the same case: a run that crashed mid-way resumes from its last
        Postgres checkpoint, and a case already paused or finished is left alone. Returns
        'started', 'resumed' or 'already_done'."""
        snap = self.graph.get_state(thread(case_id))
        if snap.values and (not snap.next or "human_gate" in snap.next):
            return "already_done"
        if snap.next:
            self.graph.invoke(None, thread(case_id))
            return "resumed"
        state = {"case_id": case_id, "customer_id": customer_id, "txn_ref": txn_ref, "text": redacted_text,
                 "created_at": created_at, "needs_human_reasons": []}
        if dedup_facts:
            state["dedup_facts"] = dedup_facts
        self.graph.invoke(state, thread(case_id))
        return "started"

    def run_case(self, case_id: str) -> str:
        """run() with the inputs read back from the stored case (the queue carries only the id)."""
        case = self.repo.get(case_id)
        if case is None:
            raise KeyError(f"case {case_id} not found")
        return self.run(case_id, case["customer_id"], case["txn_ref"], case["redacted_text"],
                        case["created_at"].isoformat(), case.get("dedup_facts"))

    def fail_case(self, case_id: str, reason: str) -> None:
        self.repo.record(case_id, "pipeline_failed", {"status": "needs_human", "needs_human_reasons": [reason]})

    def start(self, case_id: str, customer_id: int, txn_ref: str | None, redacted_text: str,
              created_at: str, dedup_facts: dict | None = None) -> None:
        """In-process mode (no REDIS_URL). Never raises: a crash lands in needs_human."""
        try:
            self.run(case_id, customer_id, txn_ref, redacted_text, created_at, dedup_facts)
        except Exception as exc:  # noqa: BLE001 - any failure must reach a human, not vanish
            log.exception("pipeline failed for %s", case_id)
            self.fail_case(case_id, f"pipeline error: {type(exc).__name__}")

    def start_waiting(self, case_id: str) -> None:
        """A queued case's turn: run it unless someone dealt with it while it waited."""
        case = self.repo.get(case_id)
        if case is not None and case["status"] == "received":
            self.start(case_id, case["customer_id"], case["txn_ref"], case["redacted_text"],
                       case["created_at"].isoformat(), case.get("dedup_facts"))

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
