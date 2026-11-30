from __future__ import annotations

import os

import fakeredis
import pytest
from riq_pipeline.jobqueue import JobQueue, Worker
from riq_pipeline.reliability import RetryPolicy


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def q(clock) -> JobQueue:
    return JobQueue(fakeredis.FakeRedis(decode_responses=True), "test", max_attempts=3, lease_s=60,
                    retry=RetryPolicy(attempts=3, base_delay_s=10, max_delay_s=100, jitter=False), clock=clock)


def test_same_idempotency_key_gives_the_same_job(q) -> None:
    a, created_a = q.enqueue({"case_id": "RIQ-1"}, idempotency_key="RIQ-1")
    b, created_b = q.enqueue({"case_id": "RIQ-1"}, idempotency_key="RIQ-1")
    assert a == b and created_a and not created_b
    assert q.stats()["ready"] == 1


def test_fifo_reserve_and_ack(q) -> None:
    first, _ = q.enqueue({"n": 1})
    q.enqueue({"n": 2})
    job = q.reserve()
    assert job.id == first and job.payload == {"n": 1} and job.attempts == 0
    q.ack(job)
    assert q.is_done(first) and q.stats() == {"ready": 1, "processing": 0, "delayed": 0, "dead": 0}


def test_failure_retries_with_backoff_then_dead_letters(q, clock) -> None:
    job_id, _ = q.enqueue({"case_id": "RIQ-2"})
    worker = Worker(q, lambda job: (_ for _ in ()).throw(RuntimeError("bank webhook 503")))
    assert worker.run_once() == "retry"
    assert q.reserve() is None                    # waiting out the 10 s backoff
    clock.t += 10
    assert worker.run_once() == "retry"           # second failure, 20 s backoff
    clock.t += 19
    assert worker.run_once() is None
    clock.t += 1
    assert worker.run_once() == "dead"            # third failure = max_attempts
    dead = q.dead_jobs()
    assert [d["id"] for d in dead] == [job_id] and dead[0]["attempts"] == 3
    assert "bank webhook 503" in dead[0]["last_error"]
    assert q.stats() == {"ready": 0, "processing": 0, "delayed": 0, "dead": 1}


def test_dead_job_can_be_requeued_and_then_succeeds(q) -> None:
    q.max_attempts = 1
    job_id, _ = q.enqueue({"x": 1})
    Worker(q, lambda job: (_ for _ in ()).throw(RuntimeError("down"))).run_once()
    assert q.requeue_dead(job_id) and not q.requeue_dead(job_id)
    assert Worker(q, lambda job: None).run_once() == "done"


def test_crashed_worker_lease_expires_and_job_is_reclaimed(q, clock) -> None:
    job_id, _ = q.enqueue({"case_id": "RIQ-3"})
    q.reserve()                                   # worker takes it, then "dies" without ack
    q.r.delete(q._k("lease", job_id))             # lease expiry, without waiting 60 s
    assert q.reclaim_expired() == 1
    clock.t += 10
    seen = []
    assert Worker(q, lambda job: seen.append(job.attempts)).run_once() == "done"
    assert seen == [1]                            # the crash counted as an attempt


def test_live_lease_is_not_reclaimed(q) -> None:
    q.enqueue({"case_id": "RIQ-4"})
    job = q.reserve()
    q.extend_lease(job)
    assert q.reclaim_expired() == 0 and q.stats()["processing"] == 1


def test_crash_after_work_before_ack_never_runs_the_job_twice(q, clock) -> None:
    job_id, _ = q.enqueue({"case_id": "RIQ-5"})
    runs = []
    job = q.reserve()
    runs.append(job.id)                           # the work happened...
    q.r.set(q._k("done", job_id), "1")            # ...and was marked done, then the worker died before release
    q.r.delete(q._k("lease", job_id))
    q.reclaim_expired()
    clock.t += 100
    assert Worker(q, lambda j: runs.append(j.id)).run_once() == "skipped"
    assert runs == [job_id]


def test_two_workers_never_get_the_same_job(q) -> None:
    q.enqueue({"n": 1})
    a, b = q.reserve(), q.reserve()
    assert a is not None and b is None


@pytest.mark.integration
def test_real_redis_round_trip() -> None:
    import redis

    url = os.environ.get("REDIS_URL") or "redis://127.0.0.1:6379/15"
    try:
        r = redis.Redis.from_url(url, decode_responses=True)
        r.ping()
    except Exception as exc:
        pytest.skip(f"redis not reachable: {exc}")
    q = JobQueue(r, "itest", max_attempts=2, lease_s=30)
    for key in r.scan_iter(f"{q.p}:*"):
        r.delete(key)
    job_id, _ = q.enqueue({"case_id": "RIQ-IT"}, idempotency_key="RIQ-IT")
    assert Worker(q, lambda job: None).run_once(block_s=1) == "done"
    assert q.is_done(job_id) and q.enqueue({"case_id": "RIQ-IT"}, idempotency_key="RIQ-IT") == (job_id, False)
    for key in r.scan_iter(f"{q.p}:*"):
        r.delete(key)


def test_dead_letter_calls_the_alert_hook_once(clock) -> None:
    dead: list[tuple] = []
    q = JobQueue(fakeredis.FakeRedis(decode_responses=True), "alert", max_attempts=2, lease_s=60,
                 retry=RetryPolicy(attempts=2, base_delay_s=1, max_delay_s=1, jitter=False), clock=clock,
                 on_dead=lambda job_id, payload, error: dead.append((job_id, payload, error)))
    job_id, _ = q.enqueue({"case_id": "RIQ-9"})
    worker = Worker(q, lambda job: (_ for _ in ()).throw(RuntimeError("boom")))
    assert worker.run_once() == "retry"
    clock.t += 5
    assert worker.run_once() == "dead"
    assert dead == [(job_id, {"case_id": "RIQ-9"}, "RuntimeError: boom")]


def test_a_failing_alert_hook_does_not_lose_the_dead_job(clock) -> None:
    def broken(*_):
        raise OSError("smtp down")

    q = JobQueue(fakeredis.FakeRedis(decode_responses=True), "alert2", max_attempts=1, lease_s=60,
                 clock=clock, on_dead=broken)
    q.enqueue({"case_id": "RIQ-10"})
    assert Worker(q, lambda job: 1 / 0).run_once() == "dead"
    assert q.stats()["dead"] == 1


def test_heartbeat_renews_the_lease_while_a_slow_job_runs(clock) -> None:
    import time as _time

    r = fakeredis.FakeRedis(decode_responses=True)
    q = JobQueue(r, "hb", max_attempts=3, lease_s=60, clock=clock)
    q.enqueue({"case_id": "RIQ-11"})
    renewals = []
    real_extend = q.extend_lease
    q.extend_lease = lambda job: (renewals.append(job.id), real_extend(job))
    Worker(q, lambda job: _time.sleep(0.35), heartbeat_s=0.1).run_once()
    assert len(renewals) >= 2
