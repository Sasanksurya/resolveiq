"""Deliver the outbox from a background thread, for the single-container deployment where
there is no pipeline-worker. Same OutboxSender, so each row is still sent exactly once.
In production NOTIFY_MODE is console: status messages reach "My complaints", nothing is
emailed."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from app.db import CaseRepo

log = logging.getLogger(__name__)
INTERVAL_S = 5.0


def start_outbox_loop(repo: CaseRepo, interval_s: float = INTERVAL_S, sender=None) -> Callable[[], None]:
    """Start the thread; returns a function that stops it."""
    if sender is None:
        from riq_notify.notifier import Notifier
        from riq_pipeline.bank_client import BankClient
        from riq_pipeline.reliability import RetryingBank

        from app.notify import OutboxSender

        sender = OutboxSender(repo, Notifier.from_env(), RetryingBank(BankClient.from_env()).get_contact)
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval_s):
            try:
                sender.run_once()
            except Exception:  # noqa: BLE001 - a database blip must not end delivery
                log.exception("outbox pass failed")

    thread = threading.Thread(target=loop, name="outbox", daemon=True)
    thread.start()

    def halt() -> None:
        stop.set()
        thread.join(timeout=10)

    return halt
