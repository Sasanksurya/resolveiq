"""The pipeline-worker process: runs queued cases, sends the outbox, alerts on dead letters.

    uv run python -m app.worker               # run forever (Ctrl+C / SIGTERM stops after the current job)
    uv run python -m app.worker dead          # list dead-lettered jobs
    uv run python -m app.worker requeue <id>  # retry a dead job after fixing the cause

Needs REDIS_URL and the app-role database URL (APP_DATABASE_URL, or DATABASE_URL + RIQ_APP_DB_*).
Each job carries only a case id. A job that keeps failing is retried with backoff
(QUEUE_MAX_ATTEMPTS, default 5), then dead-lettered: the case goes to needs_human and
ALERT_EMAIL gets an email. Prometheus metrics on METRICS_PORT (default 9101). A worker killed mid-case loses its lease; the job is reclaimed
and the case resumes from its LangGraph checkpoint.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
from dataclasses import dataclass
from pathlib import Path

from riq_pipeline.jobqueue import Job, JobQueue, Worker
from riq_pipeline.logjson import setup_logging
from riq_pipeline.metrics import serve

from app.db import CaseRepo
from app.notify import Alerter, OutboxSender, alert_address, dead_job_handler

log = logging.getLogger("riq.worker")


@dataclass
class Runtime:
    queue: JobQueue
    worker: Worker
    outbox: OutboxSender
    pipeline: object


def make_handler(pipeline):
    def handle(job: Job) -> None:
        outcome = pipeline.run_case(job.payload["case_id"])
        log.info(json.dumps({"event": "job_done", "job": job.id, "case_id": job.payload["case_id"],
                             "outcome": outcome}))
    return handle


def build_runtime(repo: CaseRepo, pipeline, queue: JobQueue, notifier, contact_of) -> Runtime:
    alerter = Alerter(notifier, alert_address())
    queue.on_dead = dead_job_handler(pipeline, alerter, queue.max_attempts)
    return Runtime(queue, Worker(queue, make_handler(pipeline)),
                   OutboxSender(repo, notifier, contact_of, alerter), pipeline)


def heartbeat(path: str | None = None) -> None:
    """Touch a file each loop; the Kubernetes liveness probe fails when it goes stale."""
    path = path or os.environ.get("HEARTBEAT_FILE", "/tmp/riq-heartbeat")
    try:
        Path(path).touch()
    except OSError:
        pass


def start_metrics(default_port: str, post_routes: dict | None = None):
    """GET /metrics (+ /health) on METRICS_PORT; METRICS_PORT=0 turns it off."""
    port = int(os.environ.get("METRICS_PORT") or default_port)
    if port == 0:
        return None
    return serve(port, os.environ.get("METRICS_HOST") or "0.0.0.0", post_routes=post_routes)


def tick(rt: Runtime, block_s: float = 2.0, send_outbox: bool = True) -> str | None:
    """One loop step: at most one pipeline job, then any due outbox rows (unless the
    notification-service sends them: WORKER_OUTBOX=0)."""
    outcome = rt.worker.run_once(block_s)
    if send_outbox:
        try:
            rt.outbox.run_once()
        except Exception:  # noqa: BLE001 - a DB blip in the outbox must not stop case processing
            log.exception("outbox pass failed")
    heartbeat()
    return outcome


def main(argv: list[str] | None = None) -> None:
    from langgraph.checkpoint.postgres import PostgresSaver
    from riq_notify.notifier import Notifier
    from riq_pipeline.bank_client import BankClient
    from riq_pipeline.reliability import RetryingBank

    from app.alert_webhook import make_route
    from app.config import database_url, load_repo_env
    from app.db import make_checkpointer_pool, make_pool
    from app.demo import demo_contact, demo_mode
    from app.main import build_pipeline

    argv = sys.argv[1:] if argv is None else argv
    setup_logging("pipeline-worker")
    load_repo_env()
    queue = JobQueue.from_env()
    if argv[:1] == ["dead"]:
        print(json.dumps(queue.dead_jobs(), indent=2))
        return
    if argv[:1] == ["requeue"] and len(argv) == 2:
        print("requeued" if queue.requeue_dead(argv[1]) else "not on the dead list")
        return
    if argv:
        raise SystemExit(__doc__)

    url = database_url()
    pool, cp_pool = make_pool(url), make_checkpointer_pool(url)
    pool.open(wait=True, timeout=30)
    cp_pool.open(wait=True, timeout=30)
    repo = CaseRepo(pool)
    pipeline = build_pipeline(None, repo, PostgresSaver(cp_pool))
    contacts = RetryingBank(BankClient.from_env())
    contact_of = demo_contact if demo_mode() else contacts.get_contact  # demo: never use a real contact
    rt = build_runtime(repo, pipeline, queue, Notifier.from_env(), contact_of)
    # The worker also takes Alertmanager's webhook (compose has no separate notification-service).
    metrics_server = start_metrics("9101", {"/alerts": make_route(rt.outbox.alerter)})

    stopping = {"now": False}

    def stop(*_):
        stopping["now"] = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    send_outbox = os.environ.get("WORKER_OUTBOX", "1") != "0"
    log.info(json.dumps({"event": "worker_started", "queue": queue.stats(), "outbox": send_outbox}))
    try:
        while not stopping["now"]:
            tick(rt, send_outbox=send_outbox)
    finally:
        if metrics_server:
            metrics_server.shutdown()
        cp_pool.close()
        pool.close()
        log.info(json.dumps({"event": "worker_stopped"}))


if __name__ == "__main__":
    main()
