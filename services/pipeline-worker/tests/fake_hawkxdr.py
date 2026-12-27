"""A stand-in HawkXDR server on 127.0.0.1, for tests. No Docker and no internet.

It speaks the two endpoints the SDK uses (POST /v1/guard/check and /v1/events) and checks the
key, the signature, the timestamp and that no nonce is used twice, written from the SDK's
description of the signature rather than by calling the SDK. Its two rules are a tiny version
of HawkXDR's own. `reply` replaces the next guard answers; `events_reply` the event answers.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API_KEY = "hxk_test-api-key-do-not-log"
KEY_ID = "test-key-id"
SIGNING_SECRET = "test-signing-secret-do-not-log"
OVERRIDE = re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE)
CLOUD_KEY = re.compile(r"\bAKIA[0-9A-Z]{16}\b")


def decision(action: str = "allow", *rules: str, **extra) -> dict:
    """A guard answer with the real server's fields."""
    return {"decision_id": "00000000-0000-4000-8000-000000000001", "action": action, "engine_error": False,
            "bypassed": False, "would_have_action": None,
            "matches": [{"rule_id": r, "severity": "high", "reason": "test rule", "tags": []} for r in rules]} | extra


def judge(check: dict) -> dict:
    if check["stage"] == "input" and OVERRIDE.search(check["content"]):
        return decision("block", "prompt_injection.instruction_override")
    if CLOUD_KEY.search(check["content"]):
        return decision("block", "leaked_secret.provider_key")
    return decision()


class FakeHawkXDR:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.events: list[dict] = []
        self.auth_errors: list[str] = []
        self.reply: tuple[int, object] | None = None         # (status, body) for every guard check
        self.events_reply: tuple[int, object] | None = None  # (status, body) for every event batch
        self.delay_s = 0.0             # before every guard answer
        self.answer_events = threading.Event()  # clear() makes event batches hang until set()
        self.answer_events.set()
        self._nonces: set[str] = set()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def env(self) -> dict[str, str]:
        return {"HAWKXDR_URL": self.url, "HAWKXDR_API_KEY": API_KEY, "HAWKXDR_KEY_ID": KEY_ID,
                "HAWKXDR_SIGNING_SECRET": SIGNING_SECRET, "HAWKXDR_TIMEOUT_S": ""}

    def wait_for_events(self, n: int, seconds: float = 5.0) -> list[dict]:
        """Events are sent in the background: wait until `n` arrived."""
        end = time.monotonic() + seconds
        while len(self.events) < n and time.monotonic() < end:
            time.sleep(0.01)
        return self.events

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def auth_error(self, path: str, headers, body: bytes) -> str | None:
        sent_at, nonce = headers.get("X-HawkXDR-Timestamp", ""), headers.get("X-HawkXDR-Nonce", "")
        signed = "\n".join(("v1", "POST", path, sent_at, nonce, hashlib.sha256(body).hexdigest()))
        expected = hmac.new(SIGNING_SECRET.encode(), signed.encode(), hashlib.sha256).hexdigest()
        if headers.get("Authorization") != f"Bearer {API_KEY}" or headers.get("X-HawkXDR-Key-Id") != KEY_ID:
            return "wrong key"
        if not hmac.compare_digest(expected, headers.get("X-HawkXDR-Signature", "")):
            return "wrong signature"
        if abs(time.time() - int(sent_at)) > 60:
            return "old timestamp"
        if nonce in self._nonces:
            return "nonce used twice"
        self._nonces.add(nonce)
        return None

    def answer(self, path: str, headers, body: bytes) -> tuple[int, object]:
        problem = self.auth_error(path, headers, body)
        if problem:
            self.auth_errors.append(problem)
            return 401, {"detail": problem}
        payload = json.loads(body)
        if path == "/v1/guard/check":
            self.checks.append(payload)
            time.sleep(self.delay_s)
            return self.reply or (200, judge(payload))
        if path == "/v1/events":
            self.events += payload["events"]
            self.answer_events.wait(10)
            return self.events_reply or (202, {"results": [{"event_id": e["event_id"], "status": "accepted"}
                                                           for e in payload["events"]]})
        return 404, {}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # keep connections open, as the real server does

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                status, reply = fake.answer(self.path, self.headers, body)
                data = reply.encode() if isinstance(reply, str) else json.dumps(reply).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the client gave up waiting, which is what the timeout tests are about

            def log_message(self, *args) -> None:
                pass

        return Handler


@contextmanager
def running() -> Iterator[FakeHawkXDR]:
    fake = FakeHawkXDR()
    try:
        yield fake
    finally:
        fake.close()
