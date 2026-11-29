"""Pluggable senders. Each one turns a Notification into a Delivery.

* ConsoleSender  logs the message and sends nothing (the default).
* SmtpEmailSender  Gmail SMTP (STARTTLS on 587) with an App Password.
* TelegramSender  Telegram Bot API sendMessage.
* AllowlistSender  wraps another sender; blocks any recipient not on the list
  (NOTIFY_MODE=test, as CLAUDE.md requires).

A sender raises TransientSendError for failures worth retrying (network,
timeouts, 429/5xx) and returns status "failed" for permanent ones (bad
address, rejected credentials). Credentials never appear in logs, reprs or
Delivery.detail.
"""

from __future__ import annotations

import json
import logging
import smtplib
from collections.abc import Callable, Iterable
from email.message import EmailMessage
from typing import Protocol

import httpx

from riq_notify.models import Delivery, Notification, mask

log = logging.getLogger(__name__)


class TransientSendError(Exception):
    """Worth retrying: the provider may accept the same message a little later."""


class Sender(Protocol):
    name: str

    def send(self, n: Notification) -> Delivery: ...


class ConsoleSender:
    """Prints what would be sent. Never contacts any provider."""

    name = "console"

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.log = logger or log

    def send(self, n: Notification) -> Delivery:
        self.log.info(json.dumps({"event": "notification_logged", "case_id": n.case_id, "channel": n.channel,
                                  "to": mask(n.to), "subject": n.subject, "body": n.body}))
        return Delivery(status="logged", channel=n.channel, to=mask(n.to), sender=self.name,
                        detail="console sender: logged, not sent")


class SmtpEmailSender:
    name = "smtp"

    def __init__(self, user: str, app_password: str, host: str = "smtp.gmail.com", port: int = 587,
                 from_addr: str | None = None, timeout_s: float = 15.0,
                 smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP) -> None:
        if not user or not app_password:
            raise ValueError("SMTP_USER and SMTP_APP_PASSWORD are required for email")
        self.user, self._password = user, app_password
        self.host, self.port, self.timeout_s = host, port, timeout_s
        self.from_addr = from_addr or user
        self._factory = smtp_factory

    def __repr__(self) -> str:  # never show the password
        return f"SmtpEmailSender(user={mask(self.user)!r}, host={self.host!r}, port={self.port})"

    def send(self, n: Notification) -> Delivery:
        if n.channel != "email":
            raise ValueError("SmtpEmailSender only sends email")
        msg = EmailMessage()
        msg["From"], msg["To"] = self.from_addr, n.to
        msg["Subject"] = n.subject or f"Update on your complaint {n.case_id}"
        msg["X-ResolveIQ-Case"] = n.case_id
        msg.set_content(n.body)
        try:
            with self._factory(self.host, self.port, timeout=self.timeout_s) as smtp:
                smtp.starttls()
                smtp.login(self.user, self._password)
                refused = smtp.send_message(msg)
        except smtplib.SMTPAuthenticationError:
            return Delivery(status="failed", channel="email", to=mask(n.to), sender=self.name,
                            detail="SMTP login rejected: check SMTP_USER and the Gmail App Password")
        except smtplib.SMTPRecipientsRefused:
            return Delivery(status="failed", channel="email", to=mask(n.to), sender=self.name,
                            detail="recipient refused by the mail server")
        except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, OSError) as exc:
            raise TransientSendError(f"SMTP unavailable: {type(exc).__name__}") from exc
        if refused:
            return Delivery(status="failed", channel="email", to=mask(n.to), sender=self.name,
                            detail="recipient refused by the mail server")
        return Delivery(status="sent", channel="email", to=mask(n.to), sender=self.name)


class TelegramSender:
    name = "telegram"
    API = "https://api.telegram.org"

    def __init__(self, bot_token: str, client: httpx.Client | None = None, timeout_s: float = 10.0) -> None:
        if not bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN is required for Telegram")
        self._token = bot_token
        self._http = client or httpx.Client(base_url=self.API, timeout=timeout_s)

    def __repr__(self) -> str:
        return "TelegramSender(token=***)"

    def send(self, n: Notification) -> Delivery:
        if n.channel != "telegram":
            raise ValueError("TelegramSender only sends Telegram messages")
        try:
            response = self._http.post(f"/bot{self._token}/sendMessage",
                                       json={"chat_id": n.to, "text": n.body, "disable_web_page_preview": True})
        except httpx.HTTPError as exc:
            # str(exc) can include the request URL, which contains the token: never log it.
            raise TransientSendError(f"Telegram unreachable: {type(exc).__name__}") from exc
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientSendError(f"Telegram returned {response.status_code}")
        data = response.json() if response.content else {}
        if response.status_code != 200 or not data.get("ok"):
            return Delivery(status="failed", channel="telegram", to=mask(n.to), sender=self.name,
                            detail=f"Telegram refused the message ({response.status_code}): "
                                   f"{str(data.get('description', ''))[:200]}")
        message_id = str((data.get("result") or {}).get("message_id", "")) or None
        return Delivery(status="sent", channel="telegram", to=mask(n.to), sender=self.name, provider_id=message_id)


class AllowlistSender:
    """Only lets through recipients on the allowlist (test mode)."""

    def __init__(self, inner: Sender, allowed: Iterable[str]) -> None:
        self.inner = inner
        self.name = f"allowlist({inner.name})"
        self.allowed = {a.strip().lower() for a in allowed if a.strip()}

    def send(self, n: Notification) -> Delivery:
        if n.to.strip().lower() not in self.allowed:
            log.warning(json.dumps({"event": "notification_blocked", "case_id": n.case_id, "channel": n.channel,
                                    "to": mask(n.to)}))
            return Delivery(status="blocked", channel=n.channel, to=mask(n.to), sender=self.name,
                            detail="test mode: recipient is not on the allowlist")
        return self.inner.send(n)
