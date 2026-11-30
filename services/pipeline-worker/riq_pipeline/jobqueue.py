"""A small Redis job queue for the pipeline, with retries and a dead-letter queue.

Keys (prefix `riq:q:<name>`):
    :ready       list   job ids waiting to run (LPUSH in, LMOVE out: FIFO)
    :processing  list   job ids a worker has reserved
    :lease:<id>  string exists while a worker holds the job (expires = worker presumed dead)
    :delayed     zset   job ids waiting to retry, scored by when they may run again
    :dead        list   job ids that failed QUEUE_MAX_ATTEMPTS times (the "failed items" list)
    :job:<id>    hash   payload (JSON), attempts, state, last_error, timestamps
    :key:<k>     string idempotency key -> job id (same key, same job)
    :done:<id>   string set once a job finished; a redelivery is acknowledged and skipped

Never processed twice:
  * enqueue() with the same idempotency key returns the existing job instead of a new one;
  * LMOVE hands a job to exactly one worker;
  * a worker that crashes loses its lease, and the job is reclaimed for another try;
  * if the crash came after the work but before the ack, the done marker makes the
    next delivery a no-op. The handler should still be idempotent (the pipeline is:
    it resumes the same LangGraph thread from its Postgres checkpoint).

Only plain Redis commands are used (no Lua), so it runs on fakeredis in tests.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from riq_pipeline.logjson import correlation
from riq_pipeline.metrics import counter, histogram
from riq_pipeline.reliability import RetryPolicy

log = logging.getLogger(__name__)

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_LEASE_S = 300
KEY_TTL_S = 7 * 24 * 3600   # how long idempotency keys and done markers are kept
JOBS = counter("riq_jobs_total", "Pipeline jobs handled, by outcome (done, skipped, retry, dead)", ["outcome"])
JOB_SECONDS = histogram("riq_job_duration_seconds", "Time to run one pipeline job (whole case)",
                        buckets=(0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300))
DEAD_LETTERED = counter("riq_jobs_dead_lettered_total", "Jobs moved to the dead-letter list", ["queue"])


@dataclass(frozen=True)
class Job:
    id: str
    payload: dict
    attempts: int


class JobQueue:
    def __init__(self, redis, name: str = "pipeline", max_attempts: int | None = None,
                 lease_s: int | None = None, retry: RetryPolicy | None = None,
                 clock: Callable[[], float] = time.time,
                 on_dead: Callable[[str, dict, str], None] | None = None) -> None:
        self.r = redis
        self.on_dead = on_dead  # (job_id, payload, last_error), e.g. email an operator
        self.p = f"riq:q:{name}"
        self.max_attempts = max_attempts or int(os.environ.get("QUEUE_MAX_ATTEMPTS") or DEFAULT_MAX_ATTEMPTS)
        self.lease_s = lease_s or int(os.environ.get("QUEUE_LEASE_S") or DEFAULT_LEASE_S)
        self.retry = retry or RetryPolicy(attempts=self.max_attempts, base_delay_s=2.0, max_delay_s=300.0)
        self.clock = clock

    @classmethod
    def from_env(cls, name: str = "pipeline", **kwargs) -> JobQueue:
        import redis

        url = os.environ.get("REDIS_URL", "").strip()
        if not url:
            raise RuntimeError("REDIS_URL is not set (see .env.example)")
        return cls(redis.Redis.from_url(url, decode_responses=True), name, **kwargs)

    # ---------- keys ----------

    def _k(self, *parts: str) -> str:
        return ":".join([self.p, *parts])

    # ---------- producer ----------

    def enqueue(self, payload: dict, idempotency_key: str | None = None) -> tuple[str, bool]:
        """Add a job. Returns (job_id, created). The same idempotency key gives the same job."""
        job_id = uuid.uuid4().hex
        if idempotency_key:
            if not self.r.set(self._k("key", idempotency_key), job_id, nx=True, ex=KEY_TTL_S):
                return self.r.get(self._k("key", idempotency_key)), False
        now = self.clock()
        self.r.hset(self._k("job", job_id), mapping={
            "payload": json.dumps(payload), "attempts": 0, "state": "ready", "enqueued_at": now})
        self.r.lpush(self._k("ready"), job_id)
        return job_id, True

    # ---------- consumer ----------

    def reserve(self, block_s: float = 0) -> Job | None:
        """Take the next ready job (after promoting due retries and reclaiming dead leases)."""
        self.promote_due()
        self.reclaim_expired()
        if block_s:
            job_id = self.r.blmove(self._k("ready"), self._k("processing"), block_s, "RIGHT", "LEFT")
        else:
            job_id = self.r.lmove(self._k("ready"), self._k("processing"), "RIGHT", "LEFT")
        if job_id is None:
            return None
        self.r.set(self._k("lease", job_id), "1", ex=self.lease_s)
        data = self.r.hgetall(self._k("job", job_id))
        self.r.hset(self._k("job", job_id), mapping={"state": "processing", "reserved_at": self.clock()})
        return Job(job_id, json.loads(data.get("payload", "{}")), int(data.get("attempts", 0)))

    def extend_lease(self, job: Job) -> None:
        """Call during long work so the job isn't reclaimed from a live worker."""
        self.r.set(self._k("lease", job.id), "1", ex=self.lease_s)

    def is_done(self, job_id: str) -> bool:
        return bool(self.r.exists(self._k("done", job_id)))

    def ack(self, job: Job) -> None:
        self.r.set(self._k("done", job.id), "1", ex=KEY_TTL_S)
        self.r.hset(self._k("job", job.id), mapping={"state": "done", "finished_at": self.clock()})
        self._release(job.id)

    def fail(self, job: Job, error: str) -> str:
        """Record a failure. Returns 'retry' (scheduled with backoff) or 'dead' (dead-lettered)."""
        attempts = self.r.hincrby(self._k("job", job.id), "attempts", 1)
        self.r.hset(self._k("job", job.id), "last_error", error[:1000])
        self._release(job.id)
        return self._retry_or_bury(job.id, attempts)

    # ---------- housekeeping ----------

    def promote_due(self) -> int:
        """Move retries whose wait is over back to the ready list."""
        moved = 0
        for job_id in self.r.zrangebyscore(self._k("delayed"), "-inf", self.clock()):
            if self.r.zrem(self._k("delayed"), job_id):  # only one worker wins the ZREM
                self.r.hset(self._k("job", job_id), "state", "ready")
                self.r.lpush(self._k("ready"), job_id)
                moved += 1
        return moved

    def reclaim_expired(self) -> int:
        """Jobs whose worker vanished (lease expired) count as a failed attempt."""
        reclaimed = 0
        for job_id in self.r.lrange(self._k("processing"), 0, -1):
            if self.r.exists(self._k("lease", job_id)):
                continue
            if self.r.lrem(self._k("processing"), 1, job_id):  # only one worker reclaims it
                attempts = self.r.hincrby(self._k("job", job_id), "attempts", 1)
                self.r.hset(self._k("job", job_id), "last_error", "worker lease expired (crash or hang)")
                self._retry_or_bury(job_id, attempts)
                reclaimed += 1
        return reclaimed

    def _retry_or_bury(self, job_id: str, attempts: int) -> str:
        if attempts >= self.max_attempts:
            self.r.hset(self._k("job", job_id), mapping={"state": "dead", "died_at": self.clock()})
            self.r.lpush(self._k("dead"), job_id)
            log.error(json.dumps({"event": "job_dead", "job": job_id, "attempts": attempts}))
            DEAD_LETTERED.inc(queue=self.p.rsplit(":", 1)[-1])
            if self.on_dead:
                data = self.r.hgetall(self._k("job", job_id))
                try:
                    self.on_dead(job_id, json.loads(data.get("payload", "{}")), data.get("last_error", ""))
                except Exception:  # noqa: BLE001 - an alert failure must not lose the dead job
                    log.exception("on_dead hook failed for job %s", job_id)
            return "dead"
        wait = self.retry.delay(attempts)
        self.r.hset(self._k("job", job_id), "state", "delayed")
        self.r.zadd(self._k("delayed"), {job_id: self.clock() + wait})
        log.warning(json.dumps({"event": "job_retry", "job": job_id, "attempts": attempts, "wait_s": round(wait, 1)}))
        return "retry"

    def _release(self, job_id: str) -> None:
        self.r.lrem(self._k("processing"), 1, job_id)
        self.r.delete(self._k("lease", job_id))

    # ---------- dead-letter queue ----------

    def dead_jobs(self) -> list[dict]:
        out = []
        for job_id in self.r.lrange(self._k("dead"), 0, -1):
            data = self.r.hgetall(self._k("job", job_id))
            out.append({"id": job_id, "payload": json.loads(data.get("payload", "{}")),
                        "attempts": int(data.get("attempts", 0)), "last_error": data.get("last_error", "")})
        return out

    def requeue_dead(self, job_id: str) -> bool:
        """An operator retries a dead job (after fixing the cause); attempts start again."""
        if not self.r.lrem(self._k("dead"), 1, job_id):
            return False
        self.r.hset(self._k("job", job_id), mapping={"attempts": 0, "state": "ready"})
        self.r.lpush(self._k("ready"), job_id)
        return True

    def stats(self) -> dict[str, int]:
        return {"ready": self.r.llen(self._k("ready")), "processing": self.r.llen(self._k("processing")),
                "delayed": self.r.zcard(self._k("delayed")), "dead": self.r.llen(self._k("dead"))}


class Worker:
    """Runs a handler for each job. A job that already finished is acknowledged and skipped."""

    def __init__(self, queue: JobQueue, handler: Callable[[Job], None], heartbeat_s: float | None = None) -> None:
        self.queue, self.handler = queue, handler
        # Renew the lease while the handler runs, so a slow but live job is never reclaimed.
        self.heartbeat_s = heartbeat_s if heartbeat_s is not None else max(1.0, queue.lease_s / 3)

    def _run_with_heartbeat(self, job: Job) -> None:
        stop = threading.Event()

        def beat() -> None:
            while not stop.wait(self.heartbeat_s):
                self.queue.extend_lease(job)

        t = threading.Thread(target=beat, name=f"lease-{job.id[:8]}", daemon=True)
        t.start()
        try:
            self.handler(job)
        finally:
            stop.set()
            t.join(timeout=1)

    def run_once(self, block_s: float = 0) -> str | None:
        """Process at most one job. Returns 'done', 'skipped', 'retry', 'dead' or None (queue empty)."""
        job = self.queue.reserve(block_s)
        if job is None:
            return None
        with correlation(str(job.payload.get("case_id") or job.id)):  # every log line names the case
            return self._run(job)

    def _run(self, job: Job) -> str:
        if self.queue.is_done(job.id):
            self.queue.ack(job)
            log.info(json.dumps({"event": "job_skipped_already_done", "job": job.id}))
            JOBS.inc(outcome="skipped")
            return "skipped"
        started = time.monotonic()
        try:
            self._run_with_heartbeat(job)
        except Exception as exc:  # noqa: BLE001 - every failure is recorded, retried or dead-lettered
            outcome = self.queue.fail(job, f"{type(exc).__name__}: {exc}")
        else:
            self.queue.ack(job)
            outcome = "done"
        JOB_SECONDS.observe(time.monotonic() - started)
        JOBS.inc(outcome=outcome)
        return outcome

    def run_forever(self, block_s: float = 5, stop: Callable[[], bool] = lambda: False) -> None:
        while not stop():
            self.run_once(block_s)
