"""Optional HawkXDR guard around the model chain, and a few security events. Off by default.

HawkXDR is an extra layer: every existing guardrail still runs. It is on only when all of
HAWKXDR_URL, HAWKXDR_API_KEY, HAWKXDR_KEY_ID and HAWKXDR_SIGNING_SECRET are set. With none of
them set, guarded() hands back the chain it was given, report_* do nothing, and neither the
SDK nor hawkxdr_client.py is imported. With only some of them set, start-up fails and names
the missing ones: a half-configured guard must not look like a working one.

When it is on, GuardedLLM asks HawkXDR about the redacted complaint (or question) before any
model sees it, and about a redacted copy of the validated answer before anyone uses it. A
block, or no usable decision, raises GuardBlocked. That is an LLMFailed, so a complaint goes
to human review and the case assistant answers without the model.

Events carry ids, counts and fixed words only. Accounts and addresses in login events are
pseudonyms made with a random key that changes at every start.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel

from riq_pipeline.config import load_env
from riq_pipeline.llm import GuardBlocked, StructuredLLM
from riq_pipeline.logjson import current_correlation_id
from riq_pipeline.redact import RedactedText, redact

if TYPE_CHECKING:  # imported at run time only when HawkXDR is on
    from riq_pipeline.hawkxdr_client import HawkClient

REQUIRED = ("HAWKXDR_URL", "HAWKXDR_API_KEY", "HAWKXDR_KEY_ID", "HAWKXDR_SIGNING_SECRET")
DEFAULT_TIMEOUT_S = 2.0
CASE_ID = re.compile(r"RIQ-\d{1,12}")
CHECKED = {"input": "text", "output": "model's answer"}  # stage -> its name in a reason

Stage = Literal["input", "output"]


@dataclass(frozen=True)
class Verdict:
    """HawkXDR's answer. `reason` is a short code or rule ids, never the checked text."""

    allowed: bool
    reason: str


class Guard(Protocol):
    def check(self, stage: Stage, text: str, session_id: str | None) -> Verdict: ...


# ---------- settings ----------


@dataclass(frozen=True)
class HawkSettings:
    url: str
    api_key: str = field(repr=False)
    key_id: str = field(repr=False)
    signing_secret: str = field(repr=False)
    timeout_s: float = DEFAULT_TIMEOUT_S

    @classmethod
    def from_env(cls) -> HawkSettings | None:
        """None when no HAWKXDR_* setting is filled in. No error message contains a value."""
        load_env()
        values = [os.environ.get(name, "").strip() for name in REQUIRED]
        if not any(values):
            return None
        missing = [name for name, value in zip(REQUIRED, values) if not value]
        if missing:
            raise RuntimeError(f"HawkXDR is only partly configured; also set {', '.join(missing)} (or clear them all)")
        if not _safe_url(values[0]):
            raise RuntimeError("HAWKXDR_URL must start with https:// (http:// only for a server on this machine)")
        return cls(*values, timeout_s=_timeout_s())


def _safe_url(url: str) -> bool:
    """The API key travels in a header, so plain http is only for a local or same-network host."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    if not host or parts.scheme not in ("https", "http"):
        return False
    return parts.scheme == "https" or _is_local(host)


def _is_local(host: str) -> bool:
    try:
        return ip_address(host).is_loopback
    except ValueError:  # a name: localhost, a compose service, or Docker's name for this machine
        return "." not in host or host == "host.docker.internal"


def _timeout_s() -> float:
    try:
        seconds = float(os.environ.get("HAWKXDR_TIMEOUT_S") or DEFAULT_TIMEOUT_S)
    except ValueError:
        seconds = 0.0
    if not (math.isfinite(seconds) and seconds > 0):
        raise RuntimeError("HAWKXDR_TIMEOUT_S must be a number of seconds above 0")
    return seconds


# ---------- the guard around the model chain ----------


class GuardedLLM:
    """A model chain that asks HawkXDR before and after every answer."""

    def __init__(self, inner: StructuredLLM, guard: Guard) -> None:
        self.inner, self.guard = inner, guard

    @property
    def name(self) -> str:
        return self.inner.name

    @property
    def last_model(self) -> str | None:
        return getattr(self.inner, "last_model", None)

    @property
    def last_usage(self) -> dict | None:
        return getattr(self.inner, "last_usage", None)

    def ask[M: BaseModel](self, system: str, complaint: RedactedText, schema: type[M],
                          context: str = "") -> M:
        self._require("input", complaint)
        answer = self.inner.ask(system, complaint, schema, context)
        self._require("output", redact("\n".join(_strings(answer.model_dump(mode="json")))).text)
        return answer

    def _require(self, stage: Stage, text: str) -> None:
        verdict = self.guard.check(stage, text, case_session())
        if not verdict.allowed:
            raise GuardBlocked(f"HawkXDR did not clear the {CHECKED[stage]}: {verdict.reason}")


def _strings(value: Any) -> Iterator[str]:
    """Every string in a model's answer: the only part that can carry text."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def case_session() -> str | None:
    """The case id of the current work. A caller can choose its correlation id, so nothing else passes."""
    current = current_correlation_id() or ""
    return current if CASE_ID.fullmatch(current) else None


# ---------- on / off ----------

_state: dict[str, HawkClient | None] = {"client": None}


def guarded(llm: StructuredLLM) -> StructuredLLM:
    """`llm` itself when HawkXDR is off; otherwise `llm` behind the guard, and events switched on."""
    settings = HawkSettings.from_env()
    if settings is None:
        _state["client"] = None
        return llm
    from riq_pipeline.hawkxdr_client import HawkClient

    client = _state["client"] = HawkClient(settings)
    return GuardedLLM(llm, client)


# ---------- events ----------


def report_injection_phrases(count: int) -> None:
    """Our own check found text in a complaint that looks like instructions to an AI."""
    _report("ai.input", "injection_phrases", count)


def report_rejected_draft(problems: int) -> None:
    """Our guardrails rejected both drafts."""
    _report("ai.output", "draft_guardrails", problems)


def report_rejected_answer() -> None:
    """Our safety check rejected a case assistant answer."""
    _report("ai.output", "assistant_safety", 1)


def report_login(ok: bool, username: str, address: str) -> None:
    """A console sign-in. HawkXDR counts failures per account and per address, both as pseudonyms."""
    client = _state["client"]
    if client is not None:
        client.send_event("auth.login" if ok else "auth.login_failed", "user",
                          client.pseudonym("account", username.strip().lower()),
                          source=client.pseudonym("address", address))


def _report(event_type: str, check: str, count: int) -> None:
    client = _state["client"]
    if client is not None:
        client.send_event(event_type, "service", "resolveiq", session_id=case_session(),
                          attributes={"check": check, "count": count})
