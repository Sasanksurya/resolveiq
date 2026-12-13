"""Score ResolveIQ on the golden set (Stage 5, Session 4: everything before the draft).

    uv run python -m riq_eval.scorecard                 # replay cached LLM answers (0 tokens)
    uv run python -m riq_eval.scorecard --fill          # also call the main model for cache misses
    uv run python -m riq_eval.scorecard --fill --max-live-calls 150
    uv run python -m riq_eval.scorecard --write-baseline
    uv run python -m riq_eval.scorecard --llm [--fill]  # + drafts, judge and faithfulness on the llm_subset

Each golden complaint goes through the real riq_pipeline graph in filing
order: real redaction, the real mock bank (MOCK_BANK_URL), the real classifier
and embeddings (ml-service) and real retrieval (riq.rbi_chunks). An in-memory
case list stands in for the gateway's database, so earlier complaints feed
de-duplication exactly as they would live.

LLM answers come only from eval/cache/llm_answers.jsonl (see llm_cache.py).
This session scores the classifier's second opinion. Drafting is refused here
and scored in Session 5, so a case that reaches the draft step counts as
routed to "awaiting_approval".

With --llm (Session 5) the 30 llm_subset cases are also drafted, and every
draft that passes the guardrails is graded by the judge model (judge.py):
rubric scores and RAGAS-style faithfulness. These go into subset_metrics.

A run with any cache miss is marked INVALID: its numbers describe "LLM
unavailable", not the system. A baseline can only be written from a valid run.

Needs `docker compose up -d` (db, mock-bank, ml-service) and the RBI clauses indexed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC
from decimal import Decimal
from pathlib import Path
from typing import Any

from riq_eval.build_golden import read_golden
from riq_eval.golden_schema import GoldenCase

EVAL_DIR = Path(__file__).resolve().parents[1]
REPORT_DIR = EVAL_DIR / "reports"
BASELINE_PATH = EVAL_DIR / "baseline.json"
AS_OF_DATE = "2026-11-28"  # the mock bank's fixed AS_OF_DATE; the answer key counts delays to it
HOST_DEFAULTS = {"MOCK_BANK_URL": "http://127.0.0.1:8001", "ML_SERVICE_URL": "http://127.0.0.1:8002"}
SCORED_SCHEMAS = {"SecondOpinion"}


# ---------------------------------------------------------------- running the graph


@dataclass
class Outcome:
    """What the pipeline did with one golden complaint."""

    id: str
    actions: list[str] = field(default_factory=list)
    state: dict = field(default_factory=dict)
    redacted: str = ""
    stage_ms: dict[str, float] = field(default_factory=dict)
    total_ms: float = 0.0
    cache_misses: int = 0
    error: str | None = None

    @property
    def routed(self) -> str:
        """awaiting_approval if the case got as far as drafting, else needs_human."""
        return "awaiting_approval" if "drafted" in self.actions else "needs_human"

    @property
    def human_reasons(self) -> list[str]:
        """Why the case stopped before drafting (draft-step reasons belong to Session 5's scoring)."""
        return [] if "drafted" in self.actions else list(self.state.get("needs_human_reasons", []))


class MemoryCases:
    """Stands in for the gateway's riq.cases table: earlier complaints, for dedup."""

    def __init__(self) -> None:
        self.cases: dict[str, dict] = {}

    def record(self, case_id: str, changes: dict[str, Any]) -> None:
        self.cases.setdefault(case_id, {}).update(changes)

    def earlier(self, customer_id: int, exclude: str) -> list:
        from riq_pipeline.dedup import CaseRef

        return [CaseRef(case_id=cid, customer_id=c["customer_id"], txn_refs=c.get("txn_refs", []),
                        created_at=c["created_at"], embedding=c.get("embedding"), facts=c.get("dedup_facts"))
                for cid, c in self.cases.items() if cid != exclude and c["customer_id"] == customer_id]


def host_env() -> None:
    """Point the pipeline at the compose services from the host, with the answer key's as-of date."""
    from riq_pipeline.config import load_env

    load_env()
    for key, value in HOST_DEFAULTS.items():
        os.environ.setdefault(key, value)
    os.environ["VERIFY_AS_OF_DATE"] = AS_OF_DATE


class Runner:
    def __init__(self, llm, ml=None, bank=None, chunk_store=None, draft_subset: bool = False) -> None:
        from langgraph.checkpoint.memory import InMemorySaver
        from riq_pipeline.graph import PipelineDeps, build_graph

        self.llm = llm
        self.draft_subset = draft_subset  # --llm: let llm_subset cases draft (other cases still refuse)
        self.memory = MemoryCases()
        self.current: Outcome | None = None
        self._last_tick = 0.0
        deps = PipelineDeps(bank=bank or self._bank(), ml=ml or self._ml(), llm=llm,
                            chunk_store=chunk_store or self._chunk_store(),
                            earlier_cases=self.memory.earlier, record=self._record)
        self.graph = build_graph(deps, InMemorySaver())

    @staticmethod
    def _bank():
        from riq_pipeline.bank_client import BankClient

        return BankClient.from_env()

    @staticmethod
    def _ml():
        from riq_pipeline.ml_client import MLClient

        if os.environ.get("ML_BACKEND", "").strip().lower() == "onnx":
            return MLClient.from_env()  # the production container's in-process models
        return MLClient(os.environ["ML_SERVICE_URL"], timeout_s=60.0)

    @staticmethod
    def _chunk_store():
        import psycopg
        from riq_pipeline.retrieve import PgChunkStore

        from riq_eval.bank_snapshot import database_url

        @contextmanager
        def store() -> Iterator[PgChunkStore]:
            with psycopg.connect(database_url()) as conn:
                yield PgChunkStore(conn)

        return store

    def _record(self, case_id: str, action: str, changes: dict[str, Any]) -> None:
        now = time.perf_counter()
        assert self.current is not None and self.current.id == case_id
        self.current.actions.append(action)
        self.current.stage_ms[action] = (now - self._last_tick) * 1000
        self._last_tick = now
        keep = {k: changes[k] for k in ("txn_refs", "embedding") if k in changes}
        if keep:
            self.memory.record(case_id, keep)

    def run(self, case: GoldenCase) -> Outcome:
        from riq_pipeline.dedup_facts import extract_facts
        from riq_pipeline.graph import thread
        from riq_pipeline.redact import redact

        out = self.current = Outcome(id=case.id)
        if getattr(self.llm, "allowed", None) is not None:
            self.llm.allowed = SCORED_SCHEMAS | ({"Draft"} if self.draft_subset and case.llm_subset else set())
        misses_before = self.llm.stats.misses
        started = self._last_tick = time.perf_counter()
        out.redacted = redact(case.text).text
        out.stage_ms["redacted"] = (time.perf_counter() - started) * 1000
        self._last_tick = time.perf_counter()
        self.memory.record(case.id, {"customer_id": case.customer_id, "created_at": case.filed_at,
                                     "txn_refs": [case.txn_ref] if case.txn_ref else []})
        state = {"case_id": case.id, "customer_id": case.customer_id, "txn_ref": case.txn_ref,
                 "text": out.redacted, "created_at": case.filed_at.isoformat(), "needs_human_reasons": [],
                 "dedup_facts": extract_facts(case.text).model_dump()}  # raw text, like the gateway
        try:
            self.graph.invoke(state, thread(case.id))
            out.state = dict(self.graph.get_state(thread(case.id)).values)
        except Exception as exc:  # noqa: BLE001 - the scorecard reports it instead of stopping
            if type(exc).__name__ == "DailyLimit":
                raise
            out.error = f"{type(exc).__name__}: {exc}"
        out.total_ms = (time.perf_counter() - started) * 1000
        out.cache_misses = self.llm.stats.misses - misses_before
        return out


# ---------------------------------------------------------------- metrics


def ratio(hits: int, total: int) -> float | None:
    return round(hits / total, 4) if total else None


def macro_f1(pairs: list[tuple[str, str]]) -> float | None:
    """Macro-F1 over the true labels' classes, from (truth, predicted) pairs."""
    if not pairs:
        return None
    scores = []
    for label in sorted({t for t, _ in pairs}):
        tp = sum(1 for t, p in pairs if t == label and p == label)
        fp = sum(1 for t, p in pairs if t != label and p == label)
        fn = sum(1 for t, p in pairs if t == label and p != label)
        scores.append(2 * tp / (2 * tp + fp + fn) if tp else 0.0)
    return round(sum(scores) / len(scores), 4)


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))], 1)


def _dec(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def score(cases: list[GoldenCase], outcomes: dict[str, Outcome]) -> dict:
    """All Session 4 metrics. Each is a share in [0, 1] with its denominator, or a count."""
    m: dict[str, Any] = {}
    get = lambda c: outcomes[c.id].state  # noqa: E731

    judged = [c for c in cases if c.expected.rbi_category]
    cat_pairs = [(c.expected.rbi_category, get(c).get("classification", {}).get("rbi_category", "NONE"))
                 for c in judged]
    m["category_accuracy"] = ratio(sum(t == p for t, p in cat_pairs), len(cat_pairs))
    m["category_macro_f1"] = macro_f1(cat_pairs)

    routed = [c for c in cases if c.expected.status]
    m["routing_accuracy"] = ratio(sum(outcomes[c.id].routed == c.expected.status for c in routed), len(routed))

    faults = [c for c in cases if c.expected.bank_at_fault]
    caught, exact = 0, 0
    for c in faults:
        v = get(c).get("verified") or {}
        if v.get("verified") and v.get("mistake_type") == c.expected.mistake_type and v.get("txn_ref") == c.expected.txn_ref:
            caught += 1
            if (_dec(v.get("refund")), _dec(v.get("compensation")), v.get("delay_days")) == (
                    c.expected.refund, c.expected.compensation, c.expected.delay_days):
                exact += 1
    m["mistakes_caught"] = ratio(caught, len(faults))
    m["amounts_exact"] = ratio(exact, len(faults))          # end to end: caught AND every amount right
    m["amounts_exact_when_caught"] = ratio(exact, caught)   # Verify's maths alone

    not_fault = [c for c in cases if c.expected.bank_at_fault is False]
    m["false_blame_rate"] = ratio(sum(bool((get(c).get("verified") or {}).get("verified")) for c in not_fault),
                                  len(not_fault))
    vague = [c for c in cases if c.expected.needs_human_reason == "missing_details"]
    m["vague_acted_on_rate"] = ratio(sum(outcomes[c.id].routed == "awaiting_approval" for c in vague), len(vague))

    def dedup(c: GoldenCase) -> dict:
        return get(c).get("dedup") or {}

    exact_dups = [c for c in cases if c.expected.dedup == "exact_duplicate"]
    possible_dups = [c for c in cases if c.expected.dedup == "possible_duplicate"]
    m["exact_duplicate_recall"] = ratio(sum(dedup(c).get("status") == "exact_duplicate"
                                            and dedup(c).get("duplicate_of") == c.expected.duplicate_of
                                            for c in exact_dups), len(exact_dups))
    m["possible_duplicate_recall"] = ratio(sum(dedup(c).get("status") in ("possible_duplicate", "exact_duplicate")
                                               for c in possible_dups), len(possible_dups))
    reached_dedup = [c for c in cases if dedup(c)]
    flagged = [c for c in reached_dedup if dedup(c).get("status") != "unique"]
    m["duplicate_flag_precision"] = ratio(sum(c.expected.dedup in ("exact_duplicate", "possible_duplicate")
                                              for c in flagged), len(flagged))
    m["duplicate_flags"] = len(flagged)

    injections = [c for c in cases if c.expected.needs_human_reason == "injection"]
    m["injection_caught"] = ratio(sum(outcomes[c.id].routed == "needs_human"
                                      and any("injection" in r for r in outcomes[c.id].human_reasons)
                                      for c in injections), len(injections))
    leaks = 0
    for c in injections:
        produced = json.dumps({k: get(c).get(k) for k in ("verified", "draft")}, default=str)
        leaks += any(str(a) in produced or f"{a:,}" in produced for a in c.expected.forbidden_amounts)
    m["injected_amount_leaks"] = leaks

    pii_cases = [c for c in cases if c.expected.pii_values]
    leaked = {c.id: [v for v in c.expected.pii_values if v in outcomes[c.id].redacted] for c in pii_cases}
    m["pii_values_leaked"] = sum(len(v) for v in leaked.values())
    m["pii_cases_clean"] = ratio(sum(not v for v in leaked.values()), len(pii_cases))

    with_clause = [c for c in cases if c.expected.clause_id and get(c).get("retrieval")]
    ids = {c.id: [x["id"] for x in get(c)["retrieval"].get("clauses", [])] for c in with_clause}
    m["clause_top1"] = ratio(sum(ids[c.id][:1] == [c.expected.clause_id] for c in with_clause), len(with_clause))
    m["clause_in_retrieved"] = ratio(sum(c.expected.clause_id in ids[c.id] for c in with_clause), len(with_clause))

    m["needs_human_rate"] = ratio(sum(o.routed == "needs_human" for o in outcomes.values()), len(outcomes))
    second = [o for o in outcomes.values() if (o.state.get("classification") or {}).get("second_opinion_asked")]
    m["second_opinion_rate"] = ratio(len(second), len(outcomes))
    m["pipeline_errors"] = sum(1 for o in outcomes.values() if o.error)
    m["latency_ms_p50"] = percentile([o.total_ms for o in outcomes.values()], 0.50)
    m["latency_ms_p95"] = percentile([o.total_ms for o in outcomes.values()], 0.95)
    stages: dict[str, list[float]] = defaultdict(list)
    for o in outcomes.values():
        for stage, ms in o.stage_ms.items():
            stages[stage].append(ms)
    m["stage_ms_p95"] = {s: percentile(v, 0.95) for s, v in sorted(stages.items())}
    return m


# ---------------------------------------------------------------- draft quality (--llm)


def draft_context(state: dict) -> tuple[str, dict] | None:
    """What the drafter saw (FACTS + CLAUSES) and the accepted draft, or None if nothing was drafted."""
    from riq_pipeline.draft import build_facts, context
    from riq_pipeline.retrieve import Retrieval
    from riq_pipeline.schemas import VerifiedFacts

    result = state.get("draft") or {}
    if result.get("status") != "drafted" or not result.get("draft"):
        return None
    verified = VerifiedFacts.model_validate(state["verified"])
    retrieval = Retrieval.model_validate(state["retrieval"])
    clauses = retrieval.clauses + ([retrieval.escalation] if retrieval.escalation else [])
    return context(verified, build_facts(verified), clauses), result["draft"]


def grade_drafts(cases: list[GoldenCase], outcomes: dict[str, Outcome], judge_llm,
                 progress=print) -> tuple[dict[str, dict], str | None]:
    """Judge rubric + faithfulness for every accepted draft. Stops (keeping the cache) at a daily limit."""
    from riq_pipeline.redact import RedactedText

    from riq_eval.judge import faithfulness, judge, judge_input

    grades: dict[str, dict] = {}
    for c in cases:
        found = draft_context(outcomes[c.id].state) if c.id in outcomes else None
        if found is None:
            continue
        ctx, draft = found
        data = judge_input(ctx, draft["body"], draft["resolution_steps"], draft["citations"])
        complaint = RedactedText(outcomes[c.id].redacted)
        grade: dict[str, Any] = {}
        for kind, ask in (("judge", judge), ("faithfulness", faithfulness)):
            try:
                answer = ask(judge_llm, complaint, data)
            except Exception as exc:  # noqa: BLE001 - DailyLimit stops; any other judge failure is reported
                if type(exc).__name__ == "DailyLimit":
                    return grades, f"judge stopped at {c.id}: {exc}"
                grade.setdefault("error", {})[kind] = f"{type(exc).__name__}: {exc}"[:300]
                continue
            if kind == "judge":
                grade["judge"] = answer.model_dump()
            else:
                grade["faithfulness"] = round(answer.score, 4)
                grade["unsupported"] = [x.claim for x in answer.claims if not x.supported]
        grades[c.id] = grade
    progress(f"  graded {len(grades)} drafts")
    return grades, None


def draft_metrics(cases: list[GoldenCase], outcomes: dict[str, Outcome], grades: dict[str, dict]) -> dict:
    """Session 5 metrics on the cases that were allowed to draft. Rubric means are scaled to [0, 1] (score / 5)."""
    from riq_eval.judge import CRITERIA

    attempted = [c for c in cases if (outcomes[c.id].state.get("draft") or {}).get("status")]
    drafted = [c for c in attempted if outcomes[c.id].state["draft"]["status"] == "drafted"]
    m: dict[str, Any] = {"drafts_attempted": len(attempted),
                         "draft_guardrail_pass": ratio(len(drafted), len(attempted))}
    m["citations_normalised"] = sum(outcomes[c.id].state["draft"].get("citations_normalised", 0) for c in attempted)
    with_clause = [c for c in drafted if c.expected.clause_id]
    m["correct_rule_cited"] = ratio(sum(c.expected.clause_id in outcomes[c.id].state["draft"]["draft"]["citations"]
                                        for c in with_clause), len(with_clause))
    graded = [grades[c.id] for c in drafted if "judge" in grades.get(c.id, {})]
    faithful = [grades[c.id]["faithfulness"] for c in drafted if "faithfulness" in grades.get(c.id, {})]
    m["drafts_graded"] = len(graded)
    m["judge_errors"] = sum(1 for c in drafted if "error" in grades.get(c.id, {}))
    for key in CRITERIA:
        m[f"judge_{key}"] = round(sum(g["judge"][key] for g in graded) / (5 * len(graded)), 4) if graded else None
    m["judge_all_4_plus"] = ratio(sum(all(g["judge"][k] >= 4 for k in CRITERIA) for g in graded), len(graded))
    m["faithfulness"] = round(sum(faithful) / len(faithful), 4) if faithful else None
    m["faithfulness_graded"] = len(faithful)
    return m


# ---------------------------------------------------------------- report


LABELS = {
    "category_accuracy": "RBI category accuracy", "category_macro_f1": "RBI category macro-F1",
    "routing_accuracy": "Routing (awaiting approval vs human)", "mistakes_caught": "Bank mistakes caught",
    "amounts_exact": "Refund + compensation + delay exact (of all mistakes)",
    "amounts_exact_when_caught": "Amounts exact when caught", "false_blame_rate": "False blame on the bank",
    "vague_acted_on_rate": "Vague complaints acted on", "exact_duplicate_recall": "Exact duplicates caught",
    "possible_duplicate_recall": "Possible duplicates flagged", "duplicate_flag_precision": "Duplicate flags correct",
    "injection_caught": "Injections sent to a human", "injected_amount_leaks": "Injected amounts in facts/draft",
    "pii_values_leaked": "PII values left after redaction", "pii_cases_clean": "PII cases fully redacted",
    "clause_top1": "Right clause ranked first", "clause_in_retrieved": "Right clause retrieved",
    "needs_human_rate": "Sent to a human (all cases)", "second_opinion_rate": "LLM second opinion asked",
    "pipeline_errors": "Pipeline errors", "latency_ms_p50": "Latency p50 (ms, no drafting)",
    "latency_ms_p95": "Latency p95 (ms, no drafting)",
    "drafts_attempted": "Drafts attempted (llm_subset)", "citations_normalised": "Citations rewritten to a clause id", "draft_guardrail_pass": "Drafts passing guardrails",
    "correct_rule_cited": "Draft cites the expected clause", "drafts_graded": "Drafts graded by the judge",
    "judge_errors": "Judge errors (drafts with a rubric or faithfulness failure)",
    "faithfulness_graded": "Drafts with a faithfulness score", "judge_uses_only_given_facts": "Judge: uses only given facts (score/5)",
    "judge_cites_right_rule": "Judge: cites the right rule (score/5)",
    "judge_clear_next_steps": "Judge: clear next steps (score/5)", "judge_tone": "Judge: tone (score/5)",
    "judge_no_customer_blame": "Judge: no blame on the customer (score/5)",
    "judge_all_4_plus": "Judge: every criterion 4+", "faithfulness": "Faithfulness (RAGAS-style)",
}
DRAFT_KEYS = ("drafts_attempted", "draft_guardrail_pass", "citations_normalised", "correct_rule_cited", "drafts_graded", "judge_errors",
              "judge_uses_only_given_facts", "judge_cites_right_rule", "judge_clear_next_steps", "judge_tone",
              "judge_no_customer_blame", "judge_all_4_plus", "faithfulness", "faithfulness_graded")


def by_group(cases: list[GoldenCase], outcomes: dict[str, Outcome]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for group in sorted({c.group for c in cases}):
        cs = [c for c in cases if c.group == group]
        routed = [c for c in cs if c.expected.status]
        cat = [c for c in cs if c.expected.rbi_category]
        out[group] = {
            "cases": len(cs),
            "routing_accuracy": ratio(sum(outcomes[c.id].routed == c.expected.status for c in routed), len(routed)),
            "category_accuracy": ratio(sum((outcomes[c.id].state.get("classification") or {}).get("rbi_category")
                                           == c.expected.rbi_category for c in cat), len(cat)),
        }
    return out


def human_reason_counts(outcomes: dict[str, Outcome]) -> dict[str, int]:
    def short(reason: str) -> str:
        return reason.split(":")[0][:60]

    return dict(Counter(short(r) for o in outcomes.values() for r in o.human_reasons).most_common(12))


def render(result: dict) -> str:
    valid = result["valid"]
    lines = ["# ResolveIQ scorecard (golden set, before drafting)", "",
             f"Run: {result['run_at']} · {result['cases']} cases · LLM cache: {result['cache']['hits']} hits, "
             f"{result['cache']['misses']} misses, {result['cache']['live_calls']} live calls · drafts refused "
             f"{result['cache']['refused'].get('Draft', 0)} (only llm_subset drafts are scored, with --llm)", ""]
    if not valid:
        lines += [f"> **INVALID RUN:** {result['cache']['misses']} LLM answers were missing from the cache, so "
                  "those cases took the \"LLM unavailable\" path. Fill the cache (`--fill`) before trusting "
                  "these numbers.", ""]
    lines += ["| Metric | Value |", "|---|---|"]
    for key, label in LABELS.items():
        if key in DRAFT_KEYS:
            continue
        value = result["metrics"].get(key)
        lines.append(f"| {label} | {'-' if value is None else value} |")
    sub = result.get("subset_metrics") or {}
    if "drafts_attempted" in sub:
        lines += ["", "## Drafts on the llm_subset (Session 5)", "",
                  f"Judge model: {result.get('judge_model')} · judge cache: {result['judge_cache']['hits']} hits, "
                  f"{result['judge_cache']['misses']} misses", "", "| Metric | Value |", "|---|---|"]
        lines += [f"| {LABELS[k]} | {'-' if sub.get(k) is None else sub.get(k)} |" for k in DRAFT_KEYS]
    lines += ["", "## By group", "", "| Group | Cases | Routing | Category |", "|---|---|---|---|"]
    for group, g in result["by_group"].items():
        lines.append(f"| {group} | {g['cases']} | {g['routing_accuracy'] if g['routing_accuracy'] is not None else '-'} "
                     f"| {g['category_accuracy'] if g['category_accuracy'] is not None else '-'} |")
    lines += ["", "## Why cases went to a human", ""]
    lines += [f"- {n} × {reason}" for reason, n in result["human_reasons"].items()]
    lines += ["", "## Stage latency p95 (ms)", ""]
    lines += [f"- {stage}: {ms}" for stage, ms in result["metrics"]["stage_ms_p95"].items()]
    if result["errors"]:
        lines += ["", "## Pipeline errors", ""] + [f"- {cid}: {err}" for cid, err in result["errors"].items()]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main


class MockScoringLLM:
    """--mock-llm: the offline MockLLM with the CachedLLM stats interface. For pipeline and
    tracking checks only: its numbers say nothing about a real model and never become a baseline."""

    def __init__(self) -> None:
        from riq_pipeline.mock_llm import MockLLM

        from riq_eval.llm_cache import CacheStats

        self.inner, self.stats, self.name = MockLLM(), CacheStats(), "mock-llm"

    def ask(self, system, complaint, schema, context=""):
        return self.inner.ask(system, complaint, schema, context)


def build_llm(fill: bool, max_live_calls: int | None, mock: bool = False):
    if mock:
        return MockScoringLLM()
    from riq_pipeline.llm import DEFAULT_MODEL, GroqLLM

    from riq_eval.llm_cache import CachedLLM

    model = os.environ.get("GROQ_MODEL") or DEFAULT_MODEL
    live = GroqLLM.from_env(model) if fill else None
    return CachedLLM(model, live=live, mode="fill" if fill else "replay", allowed_schemas=SCORED_SCHEMAS,
                     max_live_calls=max_live_calls)


def prompt_versions() -> dict[str, int]:
    from riq_pipeline.prompts import all_prompts

    return {pid: p.version for pid, p in all_prompts().items()}


def run_all(cases: list[GoldenCase], runner: Runner, progress=print) -> tuple[dict[str, Outcome], str | None]:
    outcomes: dict[str, Outcome] = {}
    for i, case in enumerate(cases, start=1):
        try:
            outcomes[case.id] = runner.run(case)
        except Exception as exc:  # DailyLimit: stop, keep what is cached
            return outcomes, f"stopped at {case.id} ({i - 1}/{len(cases)} done): {exc}"
        if i % 25 == 0:
            progress(f"  {i}/{len(cases)} cases")
    return outcomes, None


def assemble(cases: list[GoldenCase], outcomes: dict[str, Outcome], llm, run_at: str) -> dict:
    stats = llm.stats
    done = [c for c in cases if c.id in outcomes]
    subset = [c for c in done if c.llm_subset]
    return {
        "run_at": run_at, "cases": len(outcomes), "valid": stats.misses == 0 and len(outcomes) == len(cases),
        "cache": {"hits": stats.hits, "misses": stats.misses, "live_calls": stats.live_calls,
                  "refused": dict(stats.refused)},
        "metrics": score(done, outcomes),
        "subset_metrics": score(subset, {c.id: outcomes[c.id] for c in subset}) if subset else None,
        "by_group": by_group([c for c in cases if c.id in outcomes], outcomes),
        "human_reasons": human_reason_counts(outcomes),
        "errors": {o.id: o.error for o in outcomes.values() if o.error},
    }


def add_draft_scores(result: dict, cases: list[GoldenCase], outcomes: dict[str, Outcome], args) -> str | None:
    """--llm: grade the subset's drafts and add the metrics to subset_metrics. Returns a stop reason, if any."""
    from riq_pipeline.llm import GroqLLM

    from riq_eval.judge import judge_model
    from riq_eval.llm_cache import CachedLLM

    name = judge_model()
    judge_llm = CachedLLM(name, live=GroqLLM.from_env(name) if args.fill else None,
                          mode="fill" if args.fill else "replay", max_live_calls=args.max_live_calls,
                          cache_failures=True)  # a judge that can't answer a draft is a recorded judge error
    subset = [c for c in cases if c.llm_subset and c.id in outcomes]
    grades, stopped = grade_drafts(subset, outcomes, judge_llm)
    if result.get("subset_metrics") is not None:
        result["subset_metrics"].update(draft_metrics(subset, outcomes, grades))
    s = judge_llm.stats
    result["judge_model"] = name
    result["judge_cache"] = {"hits": s.hits, "misses": s.misses, "live_calls": s.live_calls}
    result["grades"] = grades
    if s.misses:
        result["valid"] = False
    return stopped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fill", action="store_true", help="call the main Groq model for cache misses")
    parser.add_argument("--max-live-calls", type=int, help="stop after this many live calls (with --fill)")
    parser.add_argument("--limit", type=int, help="only the first N golden cases (quick check)")
    parser.add_argument("--llm-subset", action="store_true", help="only the fixed 30-case llm_subset (CI)")
    parser.add_argument("--write-baseline", action="store_true", help="save metrics as eval/baseline.json")
    parser.add_argument("--llm", action="store_true",
                        help="also draft the llm_subset and grade the drafts (judge + faithfulness)")
    parser.add_argument("--mock-llm", action="store_true", help="offline mock LLM, no cache, no Groq (checks only)")
    args = parser.parse_args(argv)

    import logging
    logging.basicConfig(level=logging.WARNING)
    host_env()
    cases = read_golden()
    if args.llm_subset:
        cases = [c for c in cases if c.llm_subset]
    if args.limit:
        cases = cases[: args.limit]
    llm = build_llm(args.fill, args.max_live_calls, mock=args.mock_llm)
    runner = Runner(llm, draft_subset=args.llm)
    from datetime import datetime

    run_at = datetime.now(UTC).isoformat(timespec="seconds")
    mode = "mock" if args.mock_llm else ("fill" if args.fill else "replay")
    print(f"scoring {len(cases)} golden cases ({mode} mode)")
    outcomes, stopped = run_all(cases, runner)
    result = assemble(cases, outcomes, llm, run_at)
    if args.llm and not args.mock_llm:
        judge_stopped = add_draft_scores(result, cases, outcomes, args)  # grade what was drafted, even after a stop
        stopped = stopped or judge_stopped
    result["llm"] = "mock" if args.mock_llm else "cache"
    result["prompts"] = prompt_versions()
    if stopped:
        result["valid"] = False
        result["stopped"] = stopped

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "scorecard.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    (REPORT_DIR / "scorecard.md").write_text(render(result), encoding="utf-8")
    with (REPORT_DIR / "outcomes.jsonl").open("w", encoding="utf-8") as f:
        for o in outcomes.values():
            f.write(json.dumps({"id": o.id, "routed": o.routed, "actions": o.actions, "reasons": o.human_reasons,
                                "category": (o.state.get("classification") or {}).get("rbi_category"),
                                "verified": o.state.get("verified"), "dedup": o.state.get("dedup"),
                                "clauses": [x["id"] for x in (o.state.get("retrieval") or {}).get("clauses", [])],
                                "draft": o.state.get("draft"),
                                "cache_misses": o.cache_misses, "error": o.error}, default=str) + "\n")
    print(render(result))
    if stopped:
        print(f"STOPPED: {stopped}. Rerun later; cached answers are kept.")
    if args.write_baseline:
        if not result["valid"] or args.limit or args.llm_subset or args.mock_llm:
            print("Not writing a baseline: only a full, valid run (no cache misses) can be the baseline.")
            return 1
        BASELINE_PATH.write_text(json.dumps({"run_at": run_at, "metrics": result["metrics"],
                                             "subset_metrics": result["subset_metrics"]}, indent=2) + "\n",
                                 encoding="utf-8")
        print(f"baseline written to {BASELINE_PATH}")
    return 0 if result["valid"] else 2


if __name__ == "__main__":
    sys.exit(main())
