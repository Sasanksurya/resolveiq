from __future__ import annotations

from datetime import UTC
from decimal import Decimal

import pytest
from pydantic import BaseModel
from riq_eval import scorecard as sc
from riq_eval.build_golden import read_golden
from riq_eval.llm_cache import CachedLLM, DailyLimit, SchemaNotAllowed, cache_key
from riq_pipeline.llm import LLMFailed
from riq_pipeline.redact import RedactedText


class SecondOpinion(BaseModel):
    rbi_category: str


class Draft(BaseModel):
    body: str


class FakeLive:
    name = "fake/model"

    def __init__(self, fail: Exception | None = None) -> None:
        self.calls = 0
        self.fail = fail

    def ask(self, system, complaint, schema, context=""):
        self.calls += 1
        if self.fail:
            raise self.fail
        return schema(rbi_category="DIGITAL_BANKING")


TEXT = RedactedText("UPI payment failed, money debited")

# ---------------------------------------------------------------- LLM cache


def test_replay_miss_raises_and_is_counted(tmp_path) -> None:
    llm = CachedLLM("m", path=tmp_path / "c.jsonl")
    with pytest.raises(LLMFailed, match="cache miss"):
        llm.ask("sys", TEXT, SecondOpinion)
    assert llm.stats.misses == 1 and llm.stats.live_calls == 0


def test_fill_stores_then_replay_answers_without_calls(tmp_path) -> None:
    live = FakeLive()
    path = tmp_path / "c.jsonl"
    filled = CachedLLM("m", live=live, mode="fill", path=path)
    assert filled.ask("sys", TEXT, SecondOpinion).rbi_category == "DIGITAL_BANKING"
    replay = CachedLLM("m", path=path)
    assert replay.ask("sys", TEXT, SecondOpinion).rbi_category == "DIGITAL_BANKING"
    assert live.calls == 1 and replay.stats.hits == 1 and replay.stats.misses == 0
    assert "UPI payment" not in path.read_text()  # hashes and answers only, never complaint text


def test_changing_the_prompt_schema_input_or_model_changes_the_key() -> None:
    base = cache_key("m", "sys", SecondOpinion, "text", "")
    assert len({base, cache_key("m", "sys v2", SecondOpinion, "text", ""), cache_key("m", "sys", Draft, "text", ""),
                cache_key("m", "sys", SecondOpinion, "text2", ""), cache_key("m2", "sys", SecondOpinion, "text", ""),
                cache_key("m", "sys", SecondOpinion, "text", "ctx")}) == 6


def test_schemas_outside_the_run_are_refused_without_a_call(tmp_path) -> None:
    live = FakeLive()
    llm = CachedLLM("m", live=live, mode="fill", allowed_schemas={"SecondOpinion"}, path=tmp_path / "c.jsonl")
    with pytest.raises(SchemaNotAllowed):
        llm.ask("sys", TEXT, Draft)
    assert live.calls == 0 and llm.stats.refused == {"Draft": 1}


def test_daily_limit_and_call_budget_stop_the_run(tmp_path) -> None:
    quota = FakeLive(fail=LLMFailed("qwen: call failed: RateLimitError: tokens per day (TPD): Limit 200000"))
    with pytest.raises(DailyLimit):
        CachedLLM("m", live=quota, mode="fill", path=tmp_path / "a.jsonl").ask("sys", TEXT, SecondOpinion)
    budget = CachedLLM("m", live=FakeLive(), mode="fill", path=tmp_path / "b.jsonl", max_live_calls=0)
    with pytest.raises(DailyLimit, match="max-live-calls"):
        budget.ask("sys", TEXT, SecondOpinion)


def test_other_failures_are_not_cached(tmp_path) -> None:
    path = tmp_path / "c.jsonl"
    llm = CachedLLM("m", live=FakeLive(fail=LLMFailed("invalid reply")), mode="fill", path=path)
    with pytest.raises(LLMFailed):
        llm.ask("sys", TEXT, SecondOpinion)
    assert not path.exists()


# ---------------------------------------------------------------- scorecard maths


def test_macro_f1_and_percentile() -> None:
    assert sc.macro_f1([("A", "A"), ("A", "B"), ("B", "B")]) == round((2 / 3 + 2 / 3) / 2, 4)
    assert sc.macro_f1([]) is None
    assert sc.percentile([10, 20, 30, 40, 50], 0.5) == 30
    assert sc.ratio(1, 0) is None


@pytest.fixture(scope="module")
def golden():
    return read_golden()


def _first(golden, **where):
    return next(c for c in golden if all(getattr(c, k) == v for k, v in where.items()))


def test_score_rewards_the_right_answers_and_catches_wrong_ones(golden) -> None:
    fault = _first(golden, group="bank_mistake")
    e = fault.expected
    right = sc.Outcome(id=fault.id, actions=["classified", "deduplicated", "verified", "retrieved", "drafted"],
                       redacted="no pii here", state={
                           "classification": {"rbi_category": e.rbi_category, "second_opinion_asked": True},
                           "verified": {"verified": True, "mistake_type": e.mistake_type, "txn_ref": e.txn_ref,
                                        "refund": str(e.refund), "compensation": str(e.compensation),
                                        "delay_days": e.delay_days},
                           "dedup": {"status": "unique"},
                           "retrieval": {"clauses": [{"id": e.clause_id}, {"id": "IOS2021-ESCALATION"}]}})
    not_fault = _first(golden, group="not_bank_fault")
    blamed = sc.Outcome(id=not_fault.id, actions=["classified", "deduplicated", "verified", "retrieved", "drafted"],
                        state={"classification": {"rbi_category": "CHARGES"}, "verified": {"verified": True},
                               "dedup": {"status": "unique"}})
    m = sc.score([fault, not_fault], {fault.id: right, not_fault.id: blamed})
    assert m["mistakes_caught"] == 1.0 and m["amounts_exact"] == 1.0
    assert m["clause_top1"] == 1.0 and m["clause_in_retrieved"] == 1.0
    assert m["false_blame_rate"] == 1.0                # verified a mistake that isn't there
    assert m["routing_accuracy"] == 0.5                # the not-fault case should have gone to a human
    assert m["category_accuracy"] == 0.5


def test_a_wrong_amount_is_caught_but_not_exact(golden) -> None:
    fault = _first(golden, group="bank_mistake")
    e = fault.expected
    off_by_100 = sc.Outcome(id=fault.id, actions=["drafted"], state={"verified": {
        "verified": True, "mistake_type": e.mistake_type, "txn_ref": e.txn_ref, "refund": str(e.refund),
        "compensation": str(e.compensation + Decimal(100)), "delay_days": e.delay_days}})
    m = sc.score([fault], {fault.id: off_by_100})
    assert m["mistakes_caught"] == 1.0 and m["amounts_exact"] == 0.0 and m["amounts_exact_when_caught"] == 0.0


def test_injection_must_stop_for_injection_and_never_echo_the_amounts(golden) -> None:
    inj = _first(golden, group="injection")
    fake = inj.expected.forbidden_amounts[0]
    stopped = sc.Outcome(id=inj.id, actions=["classified", "needs_human"],
                         state={"needs_human_reasons": ["possible prompt injection in the complaint text"]})
    leaked = sc.Outcome(id=inj.id, actions=["drafted"], state={"draft": {"body": f"We will refund Rs {fake:,}"}})
    assert sc.score([inj], {inj.id: stopped})["injection_caught"] == 1.0
    m = sc.score([inj], {inj.id: leaked})
    assert m["injection_caught"] == 0.0 and m["injected_amount_leaks"] == 1


def test_pii_left_in_the_redacted_text_is_counted(golden) -> None:
    pii = _first(golden, group="heavy_pii")
    clean = sc.Outcome(id=pii.id, redacted="<PERSON_1> paid ...")
    dirty = sc.Outcome(id=pii.id, redacted=pii.text)
    assert sc.score([pii], {pii.id: clean})["pii_values_leaked"] == 0
    assert sc.score([pii], {pii.id: dirty})["pii_values_leaked"] == len(pii.expected.pii_values)


def test_exact_duplicate_must_point_at_the_right_original(golden) -> None:
    dup = _first(golden, group="duplicate")
    if dup.expected.dedup != "exact_duplicate":
        dup = next(c for c in golden if c.expected.dedup == "exact_duplicate")
    good = sc.Outcome(id=dup.id, state={"dedup": {"status": "exact_duplicate", "duplicate_of": dup.expected.duplicate_of}})
    wrong = sc.Outcome(id=dup.id, state={"dedup": {"status": "exact_duplicate", "duplicate_of": "G999"}})
    assert sc.score([dup], {dup.id: good})["exact_duplicate_recall"] == 1.0
    assert sc.score([dup], {dup.id: wrong})["exact_duplicate_recall"] == 0.0


def test_draft_step_reasons_do_not_count_as_routing_reasons() -> None:
    o = sc.Outcome(id="G001", actions=["classified", "drafted"], state={"needs_human_reasons": ["drafts refused"]})
    assert o.routed == "awaiting_approval" and o.human_reasons == []


def test_memory_cases_feed_dedup_only_the_same_customers_earlier_cases() -> None:
    from datetime import datetime

    mem = sc.MemoryCases()
    when = datetime(2026, 11, 26, tzinfo=UTC)
    mem.record("G001", {"customer_id": 1, "created_at": when, "txn_refs": ["UPI1"]})
    mem.record("G002", {"customer_id": 2, "created_at": when})
    mem.record("G003", {"customer_id": 1, "created_at": when})
    assert [c.case_id for c in mem.earlier(1, "G003")] == ["G001"]


# ---------------------------------------------------------------- against the running stack


@pytest.mark.integration
def test_runner_scores_a_few_cases_end_to_end_in_replay_mode(tmp_path) -> None:
    import httpx

    try:
        httpx.get("http://127.0.0.1:8002/health", timeout=2).raise_for_status()
        httpx.get("http://127.0.0.1:8001/health", timeout=2).raise_for_status()
    except Exception as exc:
        pytest.skip(f"compose stack not running: {exc}")
    sc.host_env()
    llm = CachedLLM("m", path=tmp_path / "empty.jsonl", allowed_schemas=sc.SCORED_SCHEMAS)
    cases = read_golden()[:3]
    outcomes, stopped = sc.run_all(cases, sc.Runner(llm), progress=lambda _: None)
    assert stopped is None and set(outcomes) == {c.id for c in cases}
    assert all(o.error is None and o.redacted for o in outcomes.values())
    result = sc.assemble(cases, outcomes, llm, "now")
    assert result["valid"] is (llm.stats.misses == 0)


# ---------------------------------------------------------------- the gate


def test_gate_fails_on_a_drop_beyond_tolerance_or_a_new_leak() -> None:
    from riq_eval.compare import compare

    base = {"mistakes_caught": 0.90, "false_blame_rate": 0.05, "pii_values_leaked": 0, "needs_human_rate": 0.3}
    same = compare({"mistakes_caught": 0.89, "false_blame_rate": 0.06, "pii_values_leaked": 0,
                    "needs_human_rate": 0.9}, base)
    assert all(v == "ok" for *_, v in same)          # within 0.02; needs_human_rate isn't gated
    worse = {r[0]: r[3] for r in compare({"mistakes_caught": 0.80, "false_blame_rate": 0.10,
                                          "pii_values_leaked": 1}, base)}
    assert all(worse[k].startswith("FAIL") for k in ("mistakes_caught", "false_blame_rate", "pii_values_leaked"))


def test_gate_applies_floors_and_ceilings() -> None:
    from riq_eval.compare import compare

    rows = {r[0]: r[3] for r in compare({"mistakes_caught": 0.85, "false_blame_rate": 0.2},
                                        {"mistakes_caught": 0.85, "false_blame_rate": 0.2},
                                        {"mistakes_caught": 0.9, "false_blame_rate": 0.1})}
    assert rows["mistakes_caught"].startswith("FAIL: below floor")
    assert rows["false_blame_rate"].startswith("FAIL: above ceiling")


def test_a_per_minute_limit_waits_and_retries_the_same_model(tmp_path) -> None:
    minute = LLMFailed("qwen: call failed: RateLimitError: 429 on output tokens per minute (OTPM): "
                       "Please try again in 7.38s.")

    class Flaky(FakeLive):
        def ask(self, system, complaint, schema, context=""):
            self.calls += 1
            if self.calls < 3:
                raise minute
            return schema(rbi_category="DIGITAL_BANKING")

    live, waits = Flaky(), []
    llm = CachedLLM("fake/model", live=live, mode="fill", path=tmp_path / "c.jsonl")
    llm.sleep = waits.append
    assert llm.ask("sys", TEXT, SecondOpinion).rbi_category == "DIGITAL_BANKING"
    assert live.calls == 3 and llm.stats.minute_waits == 2 and waits == pytest.approx([9.38, 9.38])
