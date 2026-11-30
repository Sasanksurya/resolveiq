"""Stage 9: the hand-written Prometheus exporter, JSON logs, and the metrics the pipeline emits."""

from __future__ import annotations

import json
import logging
import urllib.request
from pathlib import Path

import fakeredis
import pytest
from pydantic import BaseModel
from riq_pipeline import metrics
from riq_pipeline.jobqueue import JobQueue, Worker
from riq_pipeline.llm import GroqLLM, LLMChain
from riq_pipeline.logjson import JsonFormatter, correlation
from riq_pipeline.metrics import Cached, Registry, serve
from riq_pipeline.redact import redact
from riq_pipeline.reliability import CircuitBreaker, RetryPolicy

from tests.test_llm import FakeGroq

SERVICES = Path(__file__).resolve().parents[2]


class Answer(BaseModel):
    label: str


# ---------- exporter ----------


def test_counter_gauge_histogram_render_in_prometheus_text_format() -> None:
    reg = Registry()
    c = reg.get_or_create(metrics.Counter, "x_total", "things", ["kind"])
    c.inc(kind="a")
    c.inc(2, kind='b"q')
    g = reg.get_or_create(metrics.Gauge, "depth", "now")
    g.set(7)
    h = reg.get_or_create(metrics.Histogram, "lat_seconds", "latency", buckets=(0.1, 1))
    h.observe(0.05)
    h.observe(0.5)
    text = reg.render()
    assert "# TYPE x_total counter" in text
    assert 'x_total{kind="a"} 1.0' in text and 'x_total{kind="b\\"q"} 2.0' in text  # quotes escaped
    assert "depth 7.0" in text
    assert 'lat_seconds_bucket{le="0.1"} 1' in text and 'lat_seconds_bucket{le="1.0"} 2' in text
    assert 'lat_seconds_bucket{le="+Inf"} 2' in text and "lat_seconds_count 2" in text
    assert "lat_seconds_sum 0.55" in text


def test_same_name_returns_the_same_metric_and_wrong_labels_fail() -> None:
    reg = Registry()
    a = reg.get_or_create(metrics.Counter, "n_total", "n", ["x"])
    assert reg.get_or_create(metrics.Counter, "n_total", "n", ["x"]) is a
    with pytest.raises(ValueError):
        reg.get_or_create(metrics.Gauge, "n_total", "n", ["x"])
    with pytest.raises(ValueError):
        a.inc(y="1")
    with pytest.raises(ValueError):
        a.inc(-1, x="1")


def test_gauge_callback_is_read_at_scrape_time_and_a_failure_drops_only_that_metric() -> None:
    reg = Registry()
    state = {"n": 1}
    reg.get_or_create(metrics.Gauge, "live", "x").set_callback(lambda: state["n"])
    reg.get_or_create(metrics.Gauge, "broken", "x").set_callback(lambda: 1 / 0)
    state["n"] = 5
    text = reg.render()
    assert "live 5.0" in text and "# TYPE broken gauge" in text and "broken 0" not in text


def test_cached_reuses_the_result_within_its_ttl() -> None:
    now, calls = [0.0], []
    cached = Cached(lambda: calls.append(1) or {"n": len(calls)}, ttl_s=15, clock=lambda: now[0])
    assert cached()["n"] == 1 and cached()["n"] == 1
    now[0] = 16
    assert cached()["n"] == 2


def test_serve_answers_metrics_health_and_post_routes() -> None:
    reg = Registry()
    reg.get_or_create(metrics.Counter, "hits_total", "x").inc()
    server = serve(0, "127.0.0.1", reg, {"/echo": lambda body, headers: (201, {"got": body.decode(),
                                                                                "auth": headers.get("authorization")})})
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/metrics") as r:
            assert r.headers["Content-Type"].startswith("text/plain") and "hits_total 1.0" in r.read().decode()
        with urllib.request.urlopen(f"{base}/health") as r:
            assert json.loads(r.read()) == {"status": "ok"}
        req = urllib.request.Request(f"{base}/echo", data=b"hi", headers={"Authorization": "Bearer t"})
        with urllib.request.urlopen(req) as r:
            assert r.status == 201 and json.loads(r.read()) == {"got": "hi", "auth": "Bearer t"}
    finally:
        server.shutdown()


def test_ml_service_copies_match_the_originals() -> None:
    """ml-service doesn't depend on riq_pipeline, so it keeps copies; they must not drift."""
    for name in ("metrics.py", "logjson.py"):
        original = (SERVICES / "pipeline-worker" / "riq_pipeline" / name).read_text()
        copy = (SERVICES / "ml-service" / "ml_service" / name).read_text()
        assert copy == original, f"ml_service/{name} differs: cp riq_pipeline/{name} ../ml-service/ml_service/"


# ---------- JSON logs ----------


def _line(msg: str, *args) -> dict:
    record = logging.LogRecord("riq.test", logging.INFO, __file__, 1, msg, args, None)
    return json.loads(JsonFormatter("pipeline-worker").format(record))


def test_json_messages_are_merged_and_carry_the_correlation_id() -> None:
    with correlation("RIQ-10002"):
        line = _line(json.dumps({"event": "job_done", "outcome": "awaiting_approval", "level": "spoofed"}))
    assert line["correlation_id"] == "RIQ-10002" and line["event"] == "job_done"
    assert line["service"] == "pipeline-worker" and line["level"] == "INFO"  # reserved keys not overwritten
    assert "msg" not in line


def test_plain_messages_go_in_msg_and_case_id_is_the_fallback_correlation() -> None:
    assert _line("outbox pass %s", "failed")["msg"] == "outbox pass failed"
    assert "correlation_id" not in _line("hello")
    assert _line(json.dumps({"event": "outbox", "case_id": "RIQ-7"}))["correlation_id"] == "RIQ-7"


# ---------- what the pipeline emits ----------


def test_llm_fallback_latency_and_tokens_are_counted() -> None:
    fallbacks = metrics.REGISTRY.get("riq_llm_fallbacks_total")
    calls = metrics.REGISTRY.get("riq_llm_call_duration_seconds")
    before = (fallbacks.value(failed_model="m-main"), calls.count(model="m-backup", outcome="ok"))
    chain = LLMChain([GroqLLM(FakeGroq(TimeoutError("a"), TimeoutError("b")), "m-main"),
                      GroqLLM(FakeGroq('{"label": "ok"}'), "m-backup")])
    assert chain.ask("Classify.", redact("my card was charged twice").text, Answer).label == "ok"
    assert fallbacks.value(failed_model="m-main") == before[0] + 1
    assert calls.count(model="m-backup", outcome="ok") == before[1] + 1
    assert metrics.REGISTRY.get("riq_llm_tokens_total").value(model="m-backup", direction="out") > 0


def test_breaker_state_gauge_shows_open_breakers() -> None:
    now = [0.0]
    breaker = CircuitBreaker("test-dep", failure_threshold=2, reset_after_s=10, clock=lambda: now[0])
    state = metrics.REGISTRY.get("riq_circuit_breaker_state")
    assert state.value(breaker="test-dep") == 0
    breaker.record_failure()
    breaker.record_failure()
    assert state.value(breaker="test-dep") == 2
    assert metrics.REGISTRY.get("riq_circuit_breaker_opens_total").value(breaker="test-dep") == 1
    now[0] = 11
    assert state.value(breaker="test-dep") == 1  # half-open


def test_jobs_are_counted_by_outcome_and_dead_letters_by_queue() -> None:
    q = JobQueue(fakeredis.FakeRedis(decode_responses=True), "mtest", max_attempts=1, lease_s=60,
                 retry=RetryPolicy(attempts=1, jitter=False))
    jobs, dead = metrics.REGISTRY.get("riq_jobs_total"), metrics.REGISTRY.get("riq_jobs_dead_lettered_total")
    before = (jobs.value(outcome="done"), jobs.value(outcome="dead"), dead.value(queue="mtest"))
    seen: list[str | None] = []

    def handler(job):
        from riq_pipeline.logjson import current_correlation_id

        seen.append(current_correlation_id())
        if job.payload["case_id"] == "RIQ-2":
            raise RuntimeError("boom")

    q.enqueue({"case_id": "RIQ-1"})
    q.enqueue({"case_id": "RIQ-2"})
    worker = Worker(q, handler, heartbeat_s=60)
    assert [worker.run_once(), worker.run_once()] == ["done", "dead"]
    assert seen == ["RIQ-1", "RIQ-2"]                      # the handler ran with the case as correlation id
    assert (jobs.value(outcome="done"), jobs.value(outcome="dead"), dead.value(queue="mtest")) == (
        before[0] + 1, before[1] + 1, before[2] + 1)
