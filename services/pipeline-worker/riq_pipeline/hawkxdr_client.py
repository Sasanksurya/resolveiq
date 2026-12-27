"""The bridge to HawkXDR's async SDK. Imported only when HawkXDR is on (see hawkxdr.py).

The pipeline is ordinary blocking code on several threads and the SDK is async, so one
background thread runs an event loop that owns the SDK client and its connections. It starts
with the first check or event.

check() waits for a decision and never raises: whatever goes wrong becomes "not allowed".
send_event() never waits and never raises: an event that can't be sent is dropped.
Logs name a stage, an outcome and rule ids. They never hold content, keys or the server's
own error text.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from hawkxdr_sdk import GuardResult, HawkXDRClient, HawkXDRError, Signer

from riq_pipeline.hawkxdr import HawkSettings, Stage, Verdict
from riq_pipeline.metrics import counter

log = logging.getLogger(__name__)
CHECKS = counter("riq_hawkxdr_checks_total", "HawkXDR guard checks by stage and outcome", ["stage", "outcome"])
EVENTS = counter("riq_hawkxdr_events_total", "Security events for HawkXDR by outcome", ["outcome"])

ACTOR = "resolveiq"
EVENT_TIMEOUT_S = 5.0
MAX_PENDING_EVENTS = 50   # HawkXDR is slow or down: drop events rather than collect them in memory
EVENTS_AT_ONCE = 4        # connections used for events, so a burst can't open one each
GRACE_S = 3.0             # the SDK keeps its own time limit; this covers a stuck event loop
RULE_ID = re.compile(r"[a-z0-9_.-]{1,100}")


class HawkClient:
    def __init__(self, settings: HawkSettings) -> None:
        signer = Signer(api_key=settings.api_key, key_id=settings.key_id, signing_secret=settings.signing_secret)
        # "closed": no answer from the server counts as a block. Not configurable on purpose.
        self._sdk = HawkXDRClient(settings.url, signer, timeout_seconds=EVENT_TIMEOUT_S,
                                  guard_timeout_seconds=settings.timeout_s, guard_fail_mode="closed")
        self._timeout_s = settings.timeout_s
        self._salt = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._pending = 0
        self._sending = asyncio.Semaphore(EVENTS_AT_ONCE)

    # ---------- guard checks ----------

    def check(self, stage: Stage, text: str, session_id: str | None) -> Verdict:
        started = time.monotonic()
        outcome, verdict = self._decide(stage, text, session_id)
        CHECKS.inc(stage=stage, outcome=outcome)
        log.log(logging.INFO if outcome == "allow" else logging.WARNING,
                json.dumps({"event": "hawkxdr_check", "stage": stage, "outcome": outcome, "allowed": verdict.allowed,
                            "reason": verdict.reason, "latency_ms": round((time.monotonic() - started) * 1000)}))
        return verdict

    def _decide(self, stage: Stage, text: str, session_id: str | None) -> tuple[str, Verdict]:
        future = None
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._sdk.guard.check(stage, text, session_id=session_id, actor_id=ACTOR), self._running_loop())
            return _judge(future.result(timeout=self._timeout_s + GRACE_S))
        except HawkXDRError as exc:  # the request itself was refused, e.g. a wrong or revoked key
            return "refused", Verdict(False, f"request refused (http_{exc.status_code})")
        except Exception as exc:  # noqa: BLE001 - unchecked text must not pass, whatever went wrong
            if future is not None:
                future.cancel()
            return "unavailable", Verdict(False, f"no decision ({type(exc).__name__})")

    # ---------- events ----------

    def pseudonym(self, kind: str, value: str) -> str:
        """The same value gives the same id until this process ends; the id can't be turned back."""
        return f"{kind}-{hmac.new(self._salt, f'{kind}:{value}'.encode(errors='replace'), hashlib.sha256).hexdigest()[:16]}"

    def send_event(self, event_type: str, actor_type: str, actor_id: str, *, session_id: str | None = None,
                   source: str | None = None, attributes: dict[str, Any] | None = None) -> None:
        event = {"event_id": uuid.uuid4().hex, "type": event_type, "occurred_at": datetime.now(UTC).isoformat(),
                 "actor": {"type": actor_type, "id": actor_id}, "session_id": session_id, "source": source,
                 "attributes": attributes}
        with self._lock:
            if self._pending >= MAX_PENDING_EVENTS:
                EVENTS.inc(outcome="dropped")
                return
            self._pending += 1
        sending = self._send({k: v for k, v in event.items() if v is not None})
        try:
            asyncio.run_coroutine_threadsafe(sending, self._running_loop())
        except RuntimeError:  # no thread to run it on, or the process is stopping
            sending.close()
            self._sent("failed")

    async def _send(self, event: dict[str, Any]) -> None:
        outcome = "failed"
        try:
            async with self._sending:
                await self._sdk.send_events([event])
            outcome = "sent"
        except Exception as exc:  # noqa: BLE001 - an event must never break a case
            # Not str(exc): it can quote the server's reply.
            log.warning(json.dumps({"event": "hawkxdr_event_failed", "type": event["type"],
                                    "error": type(exc).__name__, "status": getattr(exc, "status_code", None)}))
        finally:
            self._sent(outcome)

    def _sent(self, outcome: str) -> None:
        with self._lock:
            self._pending -= 1
        EVENTS.inc(outcome=outcome)

    # ---------- the background loop ----------

    def _running_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=loop.run_forever, name="hawkxdr", daemon=True)
                self._thread.start()
                self._loop = loop  # last, so a thread that can't start is tried again next time
            return self._loop

    def close(self) -> None:
        """Close the connections and stop the thread. The process ending does the same."""
        with self._lock:
            loop, thread = self._loop, self._thread
        if loop is None or thread is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._sdk.aclose(), loop).result(timeout=EVENT_TIMEOUT_S + GRACE_S)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=GRACE_S)
        loop.close()


def _judge(result: GuardResult) -> tuple[str, Verdict]:
    """What a guard result means here. Stricter than result.allowed in one case: a policy engine
    that did not answer is a block, because its fail mode may be "open" and nothing was checked."""
    rules = ", ".join(m.rule_id for m in result.matches if RULE_ID.fullmatch(m.rule_id)) or "no rule named"
    if result.client_failure is not None:
        return "unavailable", Verdict(False, f"no decision ({result.client_failure})")
    if result.engine_error:
        return "engine_error", Verdict(False, "its policy engine did not answer")
    if not result.allowed:
        return "block", Verdict(False, f"blocked ({rules})")
    if result.bypassed:
        return "bypassed", Verdict(True, "HawkXDR's kill switch is on; nothing was checked")
    if result.would_have_action is not None:
        return "dry_run", Verdict(True, f"dry run; would have been {result.would_have_action} ({rules})")
    if result.action == "alert":
        return "alert", Verdict(True, f"alert ({rules})")
    return "allow", Verdict(True, "allowed")
