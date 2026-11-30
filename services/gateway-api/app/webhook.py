"""Signed webhooks to the bank's complaint system (HMAC-SHA256, Stripe-style header).

    X-RIQ-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">

The receiver recomputes the HMAC with the shared WEBHOOK_SECRET, compares in constant time,
and rejects a timestamp older than TOLERANCE_S (so a captured request can't be replayed later).
Signing the timestamp together with the body means neither can be changed on its own.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from collections.abc import Callable

import httpx

HEADER = "X-RIQ-Signature"
TOLERANCE_S = 300


def sign(secret: str, body: bytes, ts: int | None = None) -> str:
    ts = int(time.time()) if ts is None else ts
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify(secret: str, header: str | None, body: bytes, now: float | None = None,
           tolerance_s: int = TOLERANCE_S) -> bool:
    try:
        parts = dict(p.split("=", 1) for p in (header or "").split(","))
        ts = int(parts["t"])
    except (ValueError, KeyError):
        return False
    now = time.time() if now is None else now
    if abs(now - ts) > tolerance_s:
        return False
    expected = sign(secret, body, ts).split("v1=", 1)[1]
    return hmac.compare_digest(expected, parts.get("v1", ""))


WebhookPoster = Callable[[dict], tuple[str, str]]


def poster_from_env(transport: httpx.BaseTransport | None = None) -> WebhookPoster | None:
    """POST a signed JSON event to BANK_WEBHOOK_URL. Returns ('sent' | 'failed', detail).
    None when no URL is configured (the outbox then records the webhook as 'logged')."""
    url = (os.environ.get("BANK_WEBHOOK_URL") or "").strip()
    secret = os.environ.get("WEBHOOK_SECRET") or ""
    if not url:
        return None
    if not secret:
        raise RuntimeError("BANK_WEBHOOK_URL is set but WEBHOOK_SECRET is empty")
    client = httpx.Client(timeout=5.0, transport=transport)

    def post(event: dict) -> tuple[str, str]:
        body = json.dumps(event, separators=(",", ":"), sort_keys=True).encode()
        try:
            r = client.post(url, content=body, headers={"Content-Type": "application/json",
                                                        HEADER: sign(secret, body)})
        except httpx.HTTPError as exc:
            return "failed", f"webhook: {type(exc).__name__}"
        return ("sent", f"webhook {r.status_code}") if r.is_success else ("failed", f"webhook HTTP {r.status_code}")

    return post
