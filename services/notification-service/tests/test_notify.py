from __future__ import annotations

import logging
import smtplib

import httpx
import pytest
import respx
from riq_notify import Notification, Notifier, NotifyConfigError
from riq_notify.models import mask
from riq_notify.senders import AllowlistSender, ConsoleSender, SmtpEmailSender, TelegramSender, TransientSendError

TOKEN = "123456:FAKE-test-token-not-real"
EMAIL = Notification(case_id="RIQ-10001", channel="email", to="priya.k@example.com", subject="Resolved",
                     body="Rs 12,000 refund + Rs 700 compensation will be credited.")
TG = Notification(case_id="RIQ-10001", channel="telegram", to="987654321", body="RIQ-10001 is resolved.")


class FakeSMTP:
    """Stands in for smtplib.SMTP; records what happened, sends nothing."""

    instances: list[FakeSMTP] = []

    def __init__(self, host, port, timeout=None, fail: Exception | None = None) -> None:
        self.host, self.port, self.events, self.fail = host, port, [], fail
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        self.events.append("starttls")

    def login(self, user, password):
        self.events.append(("login", user, password))
        if isinstance(self.fail, smtplib.SMTPAuthenticationError):
            raise self.fail

    def send_message(self, msg):
        if self.fail and not isinstance(self.fail, smtplib.SMTPAuthenticationError):
            raise self.fail
        self.events.append(("send", msg["To"], msg["Subject"], msg.get_content()))
        return {}


def smtp_factory(fail=None):
    def make(host, port, timeout=None):
        return FakeSMTP(host, port, timeout, fail)
    return make


# ---------------------------------------------------------------- console (default)


def test_console_sender_logs_and_sends_nothing(caplog) -> None:
    caplog.set_level(logging.INFO)
    d = ConsoleSender().send(EMAIL)
    assert d.status == "logged" and d.to == "pr***@example.com"
    assert "priya.k@example.com" not in caplog.text   # the address is masked in logs


def test_default_mode_is_console_for_every_channel() -> None:
    n = Notifier.from_env({"SMTP_USER": "x@gmail.com", "SMTP_APP_PASSWORD": "pw", "TELEGRAM_BOT_TOKEN": TOKEN})
    assert {s.name for s in n.senders.values()} == {"console"}   # credentials alone never enable sending
    assert n.send(TG).status == "logged"


def test_unknown_mode_is_rejected() -> None:
    with pytest.raises(NotifyConfigError):
        Notifier.from_env({"NOTIFY_MODE": "yolo"})


# ---------------------------------------------------------------- email


def test_smtp_sends_with_starttls_and_login() -> None:
    FakeSMTP.instances.clear()
    d = SmtpEmailSender("bot@gmail.com", "app-pass", smtp_factory=smtp_factory()).send(EMAIL)
    smtp = FakeSMTP.instances[-1]
    assert d.status == "sent" and (smtp.host, smtp.port) == ("smtp.gmail.com", 587)
    assert smtp.events[0] == "starttls" and smtp.events[1] == ("login", "bot@gmail.com", "app-pass")
    assert smtp.events[2][1:3] == ("priya.k@example.com", "Resolved")


def test_bad_app_password_is_a_permanent_failure_without_the_password() -> None:
    sender = SmtpEmailSender("bot@gmail.com", "app-pass",
                             smtp_factory=smtp_factory(smtplib.SMTPAuthenticationError(535, b"bad")))
    d = sender.send(EMAIL)
    assert d.status == "failed" and "App Password" in d.detail and "app-pass" not in d.detail
    assert "app-pass" not in repr(sender)


def test_smtp_disconnect_is_transient() -> None:
    sender = SmtpEmailSender("bot@gmail.com", "pw", smtp_factory=smtp_factory(smtplib.SMTPServerDisconnected()))
    with pytest.raises(TransientSendError):
        sender.send(EMAIL)


# ---------------------------------------------------------------- Telegram


@respx.mock
def test_telegram_sends_and_returns_the_message_id() -> None:
    route = respx.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 42}}))
    d = TelegramSender(TOKEN).send(TG)
    assert d.status == "sent" and d.provider_id == "42" and d.to == "***4321"
    sent = route.calls.last.request
    assert b'"chat_id":"987654321"' in sent.content.replace(b" ", b"")


@respx.mock
def test_telegram_5xx_and_429_are_transient_and_400_is_permanent() -> None:
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    sender = TelegramSender(TOKEN)
    for code in (429, 502):
        respx.post(url).mock(return_value=httpx.Response(code, json={"ok": False}))
        with pytest.raises(TransientSendError):
            sender.send(TG)
    respx.post(url).mock(return_value=httpx.Response(400, json={"ok": False, "description": "chat not found"}))
    d = sender.send(TG)
    assert d.status == "failed" and "chat not found" in d.detail


@respx.mock
def test_telegram_network_error_never_leaks_the_token() -> None:
    respx.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(TransientSendError) as exc:
        TelegramSender(TOKEN).send(TG)
    assert TOKEN not in str(exc.value) and TOKEN not in repr(TelegramSender(TOKEN))


# ---------------------------------------------------------------- allowlist (test mode)


def test_allowlist_blocks_strangers_and_passes_listed_recipients() -> None:
    sender = AllowlistSender(ConsoleSender(), ["Priya.K@example.com"])
    assert sender.send(EMAIL).status == "logged"               # case-insensitive match
    stranger = EMAIL.model_copy(update={"to": "someone.else@example.com"})
    assert sender.send(stranger).status == "blocked"


@respx.mock
def test_test_mode_uses_real_senders_behind_allowlists() -> None:
    route = respx.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": {"message_id": 1}}))
    n = Notifier.from_env({"NOTIFY_MODE": "test", "TELEGRAM_BOT_TOKEN": TOKEN,
                           "TELEGRAM_ALLOWED_CHAT_IDS": "987654321, 111"})
    assert n.send(TG).status == "sent"
    assert n.send(TG.model_copy(update={"to": "555"})).status == "blocked"
    assert route.call_count == 1
    assert n.senders["email"].name == "allowlist(console)"     # no SMTP credentials: console, still allowlisted


def test_live_mode_has_no_allowlist() -> None:
    n = Notifier.from_env({"NOTIFY_MODE": "live", "SMTP_USER": "bot@gmail.com", "SMTP_APP_PASSWORD": "pw"})
    assert n.senders["email"].name == "smtp"


# ---------------------------------------------------------------- retries


class Flaky:
    name = "flaky"

    def __init__(self, failures: int) -> None:
        self.failures, self.calls = failures, 0

    def send(self, n):
        self.calls += 1
        if self.calls <= self.failures:
            raise TransientSendError("provider busy")
        return ConsoleSender().send(n)


def test_notifier_retries_transient_failures_then_gives_up() -> None:
    ok = Notifier({"email": Flaky(2), "telegram": ConsoleSender()}, attempts=3, sleep=lambda _: None)
    assert ok.send(EMAIL).attempts == 3
    down = Notifier({"email": Flaky(5), "telegram": ConsoleSender()}, attempts=3, sleep=lambda _: None)
    d = down.send(EMAIL)
    assert d.status == "failed" and "gave up after 3 attempts" in d.detail


def test_mask() -> None:
    assert mask("priya.k@example.com") == "pr***@example.com"
    assert mask("987654321") == "***4321" and mask("12") == "***"


def test_cli_logs_in_console_mode(monkeypatch, capsys) -> None:
    from riq_notify import send

    monkeypatch.setenv("NOTIFY_MODE", "console")
    assert send.main(["--channel", "telegram", "--to", "987654321", "--body", "hello"]) == 0
    assert "logged" in capsys.readouterr().out
