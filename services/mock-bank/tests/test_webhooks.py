"""The signed webhook receiver (no database needed)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest
from app import webhooks
from fastapi import FastAPI
from fastapi.testclient import TestClient

SECRET = "s3cret-for-tests"


def signed(body: bytes, ts: int | None = None, secret: str = SECRET) -> dict:
    ts = int(time.time()) if ts is None else ts
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return {"X-RIQ-Signature": f"t={ts},v1={mac}", "Content-Type": "application/json"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("WEBHOOK_SECRET", SECRET)
    webhooks._received.clear()
    app = FastAPI()
    app.include_router(webhooks.router)
    return TestClient(app)


BODY = json.dumps({"event": "complaint.resolved", "case_id": "RIQ-1", "status": "approved",
                   "reply": "Dear Customer"}).encode()


def test_good_signature_is_accepted_and_listed_without_reply_text(client) -> None:
    assert client.post("/v1/webhooks/complaint-update", content=BODY, headers=signed(BODY)).status_code == 202
    [got] = client.get("/v1/webhooks/received").json()
    assert got["case_id"] == "RIQ-1" and "reply" not in got


@pytest.mark.parametrize("headers", [
    {},                                                    # unsigned
    signed(BODY, secret="wrong"),                          # wrong key
    signed(BODY, ts=int(time.time()) - 301),               # replay outside the window
    signed(BODY + b" "),                                   # signed a different body
])
def test_bad_signatures_are_rejected(client, headers) -> None:
    assert client.post("/v1/webhooks/complaint-update", content=BODY, headers=headers).status_code == 401
    assert client.get("/v1/webhooks/received").json() == []


def test_unconfigured_receiver_refuses(client, monkeypatch) -> None:
    monkeypatch.delenv("WEBHOOK_SECRET")
    assert client.post("/v1/webhooks/complaint-update", content=BODY, headers=signed(BODY)).status_code == 503
