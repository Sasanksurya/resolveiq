"""The bank's side of ResolveIQ's webhook: POST /v1/webhooks/complaint-update.

Every request must carry X-RIQ-Signature: t=<unix>,v1=<HMAC-SHA256 of "<t>.<raw body>">
with the shared WEBHOOK_SECRET. A bad signature gets 401; one older than 5 minutes is a
replay and gets 401 too. Accepted events are kept in memory (the API's database role is
read-only) and listed at GET /v1/webhooks/received, so the gate can see what arrived.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from collections import deque

from fastapi import APIRouter, HTTPException, Request

HEADER = "X-RIQ-Signature"
TOLERANCE_S = 300

router = APIRouter()
_received: deque[dict] = deque(maxlen=200)


def verify(secret: str, header: str | None, body: bytes, now: float | None = None) -> bool:
    try:
        parts = dict(p.split("=", 1) for p in (header or "").split(","))
        ts = int(parts["t"])
    except (ValueError, KeyError):
        return False
    if abs((time.time() if now is None else now) - ts) > TOLERANCE_S:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts.get("v1", ""))


@router.post("/v1/webhooks/complaint-update", status_code=202)
async def complaint_update(request: Request) -> dict:
    secret = os.environ.get("WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(503, "webhook receiver not configured")
    body = await request.body()
    if not verify(secret, request.headers.get(HEADER), body):
        raise HTTPException(401, "bad or expired signature")
    event = json.loads(body)
    _received.append({"case_id": event.get("case_id"), "event": event.get("event"),
                      "status": event.get("status"), "received_at": time.time()})
    return {"accepted": True}


@router.get("/v1/webhooks/received")
def received() -> list[dict]:
    """Case ids and event types only (no reply text)."""
    return list(_received)
