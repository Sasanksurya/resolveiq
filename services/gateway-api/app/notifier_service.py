"""The notification-service process: sends the outbox, nothing else.

    python -m app.notifier_service      # Kubernetes deployment "notification-service"

In Kubernetes the pipeline-worker runs with WORKER_OUTBOX=0 and this process sends every
outbox row (customer replies by email, status messages, signed bank webhooks). Rows are
locked with SKIP LOCKED, so running it next to a worker that still sends is safe too.
It touches HEARTBEAT_FILE every pass for the liveness probe. On METRICS_PORT (default 9102) it
serves GET /metrics and POST /alerts (Alertmanager's webhook: alerts become emails to ALERT_EMAIL,
allowlisted in NOTIFY_MODE=test; see app/alert_webhook.py).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import time

from riq_pipeline.logjson import setup_logging

from app.alert_webhook import make_route
from app.notify import Alerter, OutboxSender, alert_address
from app.worker import heartbeat, start_metrics

log = logging.getLogger("riq.notifier")


def main() -> None:
    from riq_notify.notifier import Notifier
    from riq_pipeline.bank_client import BankClient
    from riq_pipeline.reliability import RetryingBank

    from app.config import database_url, load_repo_env
    from app.db import CaseRepo, make_pool
    from app.demo import demo_contact, demo_mode

    setup_logging("notification-service")
    load_repo_env()
    pool = make_pool(database_url())
    pool.open(wait=True, timeout=30)
    notifier = Notifier.from_env()
    contacts = RetryingBank(BankClient.from_env())
    alerter = Alerter(notifier, alert_address())
    contact_of = demo_contact if demo_mode() else contacts.get_contact  # demo: never use a real contact
    sender = OutboxSender(CaseRepo(pool), notifier, contact_of, alerter)
    metrics_server = start_metrics("9102", {"/alerts": make_route(alerter)})
    interval = float(os.environ.get("NOTIFIER_POLL_S") or 2.0)

    stopping = {"now": False}

    def stop(*_):
        stopping["now"] = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info(json.dumps({"event": "notifier_started", "poll_s": interval}))
    try:
        while not stopping["now"]:
            try:
                sender.run_once()
            except Exception:  # noqa: BLE001 - a DB blip must not kill the loop; the probe watches it
                log.exception("outbox pass failed")
            heartbeat()
            time.sleep(interval)
    finally:
        if metrics_server:
            metrics_server.shutdown()
        pool.close()
        log.info(json.dumps({"event": "notifier_stopped"}))


if __name__ == "__main__":
    main()
