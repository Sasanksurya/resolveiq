"""Stage 7: signed bank webhook (retries -> dead letter), status messages, status endpoints."""

from __future__ import annotations

import json

import httpx
from app.notify import OutboxSender
from app.webhook import HEADER, poster_from_env, sign, verify

from tests.conftest import BANK_KEY, file, login
from tests.test_stage6 import ME, alert_to, drain, stack  # noqa: F401  (alert_to: autouse fixture)

SECRET = "s3cret-for-tests"


# ---------- signing ----------


def test_signature_round_trip_and_tampering() -> None:
    body = b'{"case_id":"RIQ-1"}'
    header = sign(SECRET, body, ts=1_000_000)
    assert verify(SECRET, header, body, now=1_000_010)
    assert not verify(SECRET, header, body + b" ", now=1_000_010)          # body changed
    assert not verify("other", header, body, now=1_000_010)                # wrong key
    assert not verify(SECRET, header.replace("t=1000000", "t=1000001"), body, now=1_000_010)  # ts changed
    assert not verify(SECRET, None, body) and not verify(SECRET, "garbage", body)


def test_old_signature_is_a_replay() -> None:
    body = b"{}"
    assert not verify(SECRET, sign(SECRET, body, ts=1_000_000), body, now=1_000_000 + 301)


def test_poster_signs_what_it_sends(monkeypatch) -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    monkeypatch.setenv("BANK_WEBHOOK_URL", "http://bank.test/hook")
    monkeypatch.setenv("WEBHOOK_SECRET", SECRET)
    post = poster_from_env(httpx.MockTransport(handler))
    assert post({"case_id": "RIQ-1"}) == ("sent", "webhook 200")
    [req] = seen
    assert verify(SECRET, req.headers[HEADER], req.content)
    assert json.loads(req.content) == {"case_id": "RIQ-1"}


def test_no_url_means_no_poster(monkeypatch) -> None:
    monkeypatch.delenv("BANK_WEBHOOK_URL", raising=False)
    assert poster_from_env() is None


# ---------- outbox: status messages + webhook ----------


def _approved_case(client, rt) -> str:
    case_id = file(client).json()["case_id"]
    drain(rt)
    assert client.post(f"/v1/cases/{case_id}/approve", headers=login(client)).json()["status"] == "approved"
    return case_id


def test_status_messages_and_webhook_are_sent_once(db, test_db) -> None:
    with stack(test_db) as (client, queue, rt, sender, _, _):
        case_id = _approved_case(client, rt)
        events = []
        outbox = OutboxSender(client.app.state.repo, rt.outbox.notifier, lambda cid: ME, None,
                              webhook=lambda e: (events.append(e), ("sent", "webhook 200"))[1])
        outbox.run_once(limit=20)
        outbox.run_once(limit=20)
        rows = {r["kind"]: r["status"] for r in client.app.state.repo.outbox_rows(case_id)}
        assert rows == {"status_registered": "logged", "status_in_progress": "logged",
                        "customer_reply": "sent", "bank_webhook": "sent", "status_resolved": "logged"}
        [event] = events
        assert event["event"] == "complaint.resolved" and event["case_id"] == case_id
        assert event["status"] == "approved" and "Rs 12,700.00" in event["reply"]


def test_webhook_down_retries_then_dead_letters_with_alert(db, test_db) -> None:
    with stack(test_db) as (client, queue, rt, sender, _, _):
        case_id = _approved_case(client, rt)
        outbox = OutboxSender(client.app.state.repo, rt.outbox.notifier, lambda cid: ME, rt.outbox.alerter,
                              max_attempts=3, base_delay_s=0, webhook=lambda e: ("failed", "webhook HTTP 503"))
        statuses = []
        for _ in range(3):
            statuses += [r["status"] for r in outbox.run_once(limit=20) if r["kind"] == "bank_webhook"]
        assert statuses == ["retry", "retry", "dead"]
        [row] = client.app.state.repo.outbox_rows(case_id, "bank_webhook")
        assert row["status"] == "dead" and row["attempts"] == 3 and "503" in row["last_error"]
        assert any("bank_webhook" in a.subject for a in sender.sent)


# ---------- status endpoints ----------


def test_status_endpoint_is_customer_safe(db, test_db) -> None:
    with stack(test_db) as (client, queue, rt, sender, _, _):
        key = {"X-API-Key": BANK_KEY}
        case_id = file(client).json()["case_id"]
        assert client.get(f"/v1/complaints/{case_id}/status").status_code == 401
        rt.outbox.run_once()
        body = client.get(f"/v1/complaints/{case_id}/status", headers=key).json()
        assert body["status"] == "Registered"
        assert [m["status"] for m in body["messages"]] == ["Registered"]
        assert case_id in body["messages"][0]["text"]
        drain(rt)
        client.post(f"/v1/cases/{case_id}/approve", headers=login(client))
        drain(rt, 3)
        body = client.get(f"/v1/complaints/{case_id}/status", headers=key).json()
        assert body["status"] == "Resolved"
        assert [m["status"] for m in body["messages"]] == ["Registered", "In progress", "Resolved"]
        assert set(body) == {"case_id", "status", "filed_at", "updated_at", "messages"}  # no text, no amounts
        assert client.get("/v1/complaints/RIQ-99999999/status", headers=key).status_code == 404
        mine = client.get("/v1/customers/201/complaints", headers=key).json()
        assert [c["case_id"] for c in mine] == [case_id]
        assert client.get("/v1/customers/202/complaints", headers=key).json() == []


# ---------- shadow mode (Stage 8) ----------


def test_shadow_mode_runs_everything_but_sends_nothing(db, test_db) -> None:
    with stack(test_db) as (client, queue, rt, sender, _, _):
        case_id = _approved_case(client, rt)
        events = []
        outbox = OutboxSender(client.app.state.repo, rt.outbox.notifier, lambda cid: ME, None, shadow=True,
                              webhook=lambda e: (events.append(e), ("sent", "webhook 200"))[1])
        outbox.run_once(limit=20)
        rows = {r["kind"]: (r["status"], r["last_error"]) for r in client.app.state.repo.outbox_rows(case_id)}
        assert rows["customer_reply"] == ("logged", "shadow mode: not sent")
        assert rows["bank_webhook"] == ("logged", "shadow mode: not sent")
        assert rows["status_resolved"][0] == "logged"          # internal status messages still recorded
        assert sender.sent == [] and events == []               # no email, no webhook


def test_shadow_mode_flag(monkeypatch) -> None:
    from app.notify import shadow_mode

    assert shadow_mode({}) is False and shadow_mode({"SHADOW_MODE": "1"}) is True
    assert shadow_mode({"SHADOW_MODE": "true"}) is True and shadow_mode({"SHADOW_MODE": "0"}) is False
