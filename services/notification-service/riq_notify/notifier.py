"""Picks the sender for each channel from env vars, and retries transient failures.

NOTIFY_MODE:
    console (default)  every channel uses ConsoleSender: logged, never sent
    test               real senders, but only to ALLOWED_EMAILS / TELEGRAM_ALLOWED_CHAT_IDS
    live               real senders, no allowlist

A channel whose credentials are missing falls back to the console sender (with a
warning), so a half-configured setup never sends to the wrong place or crashes.
"""

from __future__ import annotations

import json
import logging
import os
import random
import time
from collections.abc import Callable
from pathlib import Path

from riq_notify.models import Channel, Delivery, Notification, mask
from riq_notify.senders import (
    AllowlistSender,
    ConsoleSender,
    Sender,
    SmtpEmailSender,
    TelegramSender,
    TransientSendError,
)

log = logging.getLogger(__name__)
REPO_ROOT = Path(__file__).resolve().parents[3]
MODES = ("console", "test", "live")


class NotifyConfigError(ValueError):
    pass


def _split(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


class Notifier:
    def __init__(self, senders: dict[Channel, Sender], attempts: int = 3, base_delay_s: float = 1.0,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.senders, self.attempts, self.base_delay_s, self.sleep = senders, attempts, base_delay_s, sleep

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Notifier:
        if env is None:
            from dotenv import load_dotenv

            load_dotenv(REPO_ROOT / ".env")
            env = dict(os.environ)
        mode = (env.get("NOTIFY_MODE") or "console").strip().lower()
        if mode not in MODES:
            raise NotifyConfigError(f"NOTIFY_MODE must be one of {MODES}, got {mode!r}")
        console = ConsoleSender()
        if mode == "console":
            return cls({"email": console, "telegram": console})

        senders: dict[Channel, Sender] = {}
        if env.get("SMTP_USER") and env.get("SMTP_APP_PASSWORD"):
            senders["email"] = SmtpEmailSender(env["SMTP_USER"], env["SMTP_APP_PASSWORD"],
                                               host=env.get("SMTP_HOST") or "smtp.gmail.com",
                                               port=int(env.get("SMTP_PORT") or 587),
                                               from_addr=env.get("SMTP_FROM") or None)
        if env.get("TELEGRAM_BOT_TOKEN"):
            senders["telegram"] = TelegramSender(env["TELEGRAM_BOT_TOKEN"])
        for channel in ("email", "telegram"):
            if channel not in senders:
                log.warning(json.dumps({"event": "notify_channel_unconfigured", "channel": channel,
                                        "using": "console"}))
                senders[channel] = console
        if mode == "test":
            senders["email"] = AllowlistSender(senders["email"], _split(env.get("ALLOWED_EMAILS")))
            senders["telegram"] = AllowlistSender(senders["telegram"], _split(env.get("TELEGRAM_ALLOWED_CHAT_IDS")))
        return cls(senders)

    def send(self, n: Notification) -> Delivery:
        sender = self.senders[n.channel]
        for attempt in range(1, self.attempts + 1):
            try:
                delivery = sender.send(n)
            except TransientSendError as exc:
                if attempt == self.attempts:
                    delivery = Delivery(status="failed", channel=n.channel, to=mask(n.to), sender=sender.name,
                                        detail=f"gave up after {attempt} attempts: {exc}")
                    break
                wait = random.uniform(0, self.base_delay_s * 2 ** (attempt - 1))
                log.warning(json.dumps({"event": "notify_retry", "case_id": n.case_id, "attempt": attempt,
                                        "wait_s": round(wait, 2), "error": str(exc)}))
                self.sleep(wait)
                continue
            delivery = delivery.model_copy(update={"attempts": attempt})
            break
        log.info(json.dumps({"event": "notification", "case_id": n.case_id, **delivery.model_dump()}))
        return delivery
