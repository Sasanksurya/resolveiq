from __future__ import annotations

import json

import httpx
import pytest
from resolveiq import ApiError, ResolveIQ, WebhookSignatureError

STATUS = {"case_id": "RIQ-10042", "status": "In progress", "filed_at": "2026-11-30T10:00:00Z",
          "updated_at": "2026-11-30T10:00:05Z",
          "messages": [{"status": "Registered", "text": "registered", "at": "2026-11-30T10:00:01Z"}]}


def client_with(handler) -> ResolveIQ:
    return ResolveIQ("http://riq.test/", api_key="k3y", transport=httpx.MockTransport(handler))


def test_create_sends_key_idempotency_and_body() -> None:
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(202, json={"case_id": "RIQ-10042", "status": "received"})

    accepted = client_with(handler).complaints.create(201, "UPI debited, not credited", txn_ref="UPI1",
                                                      idempotency_key="idem-12345")
    [req] = seen
    assert req.url.path == "/v1/complaints" and req.headers["X-API-Key"] == "k3y"
    assert req.headers["Idempotency-Key"] == "idem-12345"
    assert json.loads(req.content) == {"customer_id": 201, "text": "UPI debited, not credited", "txn_ref": "UPI1"}
    assert accepted.case_id == "RIQ-10042" and accepted.idempotency_key == "idem-12345"


def test_create_makes_an_idempotency_key() -> None:
    keys = []

    def handler(req):
        keys.append(req.headers["Idempotency-Key"])
        return httpx.Response(202, json={"case_id": "RIQ-1", "status": "received"})

    client_with(handler).complaints.create(201, "x" * 30)
    assert keys[0].startswith("sdk-") and len(keys[0]) > 20


def test_status_and_customer_list() -> None:
    def handler(req):
        if req.url.path == "/v1/complaints/RIQ-10042/status":
            return httpx.Response(200, json=STATUS)
        assert req.url.path == "/v1/customers/201/complaints"
        return httpx.Response(200, json=[STATUS])

    c = client_with(handler)
    s = c.complaints.status("RIQ-10042")
    assert s.status == "In progress" and s.messages[0].status == "Registered"
    assert [x.case_id for x in c.customers.complaints(201)] == ["RIQ-10042"]


def test_wait_until_polls(monkeypatch) -> None:
    answers = iter(["Registered", "In progress", "Resolved"])
    monkeypatch.setattr("time.sleep", lambda _: None)
    c = client_with(lambda req: httpx.Response(200, json={**STATUS, "status": next(answers)}))
    assert c.complaints.wait_until("RIQ-10042", {"Resolved"}).status == "Resolved"


def test_errors_carry_status_and_detail() -> None:
    c = client_with(lambda req: httpx.Response(401, json={"detail": "invalid API key"}))
    with pytest.raises(ApiError) as e:
        c.complaints.status("RIQ-1")
    assert e.value.status_code == 401 and e.value.detail == "invalid API key"


def test_webhook_verify_round_trip_and_rejections() -> None:
    hooks = ResolveIQ("http://x", "k").webhooks
    body = b'{"event":"complaint.resolved","case_id":"RIQ-1"}'
    header = hooks.sign(body, "s3cret", ts=1_000_000)
    assert hooks.verify(body, header, "s3cret", now=1_000_030)["case_id"] == "RIQ-1"
    for bad_body, bad_header, secret, now in [
        (body + b" ", header, "s3cret", 1_000_030),   # body changed
        (body, header, "wrong", 1_000_030),            # wrong secret
        (body, header, "s3cret", 1_000_000 + 301),     # replay
        (body, None, "s3cret", 1_000_030),             # unsigned
    ]:
        with pytest.raises(WebhookSignatureError):
            hooks.verify(bad_body, bad_header, secret, now=now)


def test_verifies_a_signature_made_by_the_gateway() -> None:
    # Test vector from services/gateway-api/app/webhook.py: sign("s3cret", body, ts=1700000000)
    body = b'{"case_id":"RIQ-7","event":"complaint.resolved"}'
    header = "t=1700000000,v1=2f16526db16202a7a6dfff59e5bda169b36f859ebbeb138766dc95acbc062e91"
    event = ResolveIQ("http://x", "k").webhooks.verify(body, header, "s3cret", now=1_700_000_010)
    assert event == {"case_id": "RIQ-7", "event": "complaint.resolved"}
