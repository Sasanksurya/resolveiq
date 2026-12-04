"""Maker-checker, the escalation chain, timeouts, the assistant and the reports."""

from datetime import UTC, datetime, timedelta

import pytest
from app import workflow
from fastapi.testclient import TestClient

from tests.conftest import FakeBank, file, login, make_client


@pytest.fixture(autouse=True)
def real_limit(as_of, monkeypatch):
    monkeypatch.setenv("MAKER_CHECKER_LIMIT", "10000")


def case(client: TestClient, case_id: str, h: dict) -> dict:
    return client.get(f"/v1/cases/{case_id}", headers=h).json()


def test_over_the_limit_needs_a_different_manager(client) -> None:
    maker, checker = login(client, "asha"), login(client, "meera")
    case_id = file(client).json()["case_id"]  # total Rs 12,700
    assert case(client, case_id, maker)["needs_checker"] is True
    r = client.post(f"/v1/cases/{case_id}/approve", headers=maker)
    assert r.json()["status"] == "pending_checker"
    c = case(client, case_id, maker)
    assert c["maker"] == "asha" and c["final_reply"] is None and c["proposed_reply"]
    assert client.post(f"/v1/cases/{case_id}/approve", headers=maker).status_code == 409
    assert client.post(f"/v1/cases/{case_id}/escalate", headers=maker).status_code == 409
    own = client.post(f"/v1/cases/{case_id}/check", headers=maker, json={"decision": "approve"})
    assert own.status_code == 403
    ok = client.post(f"/v1/cases/{case_id}/check", headers=checker, json={"decision": "approve"})
    assert ok.json()["status"] == "approved"
    c = case(client, case_id, maker)
    assert c["decided_by"] == "meera" and c["final_reply"].startswith("Dear Customer")


def test_a_manager_cannot_check_their_own_proposal(client) -> None:
    h = login(client, "meera")
    case_id = file(client).json()["case_id"]
    client.post(f"/v1/cases/{case_id}/approve", headers=h)
    assert client.post(f"/v1/cases/{case_id}/check", headers=h, json={"decision": "approve"}).status_code == 403


def test_checker_return_needs_a_reason_and_restores_the_case(client) -> None:
    maker, checker = login(client, "asha"), login(client, "meera")
    case_id = file(client).json()["case_id"]
    client.post(f"/v1/cases/{case_id}/approve", headers=maker)
    url = f"/v1/cases/{case_id}/check"
    assert client.post(url, headers=checker, json={"decision": "return"}).status_code == 422
    r = client.post(url, headers=checker, json={"decision": "return", "note": "check the date"})
    assert r.json()["status"] == "awaiting_approval"
    c = case(client, case_id, maker)
    assert c["maker"] is None and c["audit"][-1]["after"]["decision"]["note"] == "check the date"


def test_under_the_limit_is_approved_by_one_person(client, monkeypatch) -> None:
    monkeypatch.setenv("MAKER_CHECKER_LIMIT", "12700")  # exactly the total: not "over"
    h = login(client)
    case_id = file(client).json()["case_id"]
    assert client.post(f"/v1/cases/{case_id}/approve", headers=h).json()["status"] == "approved"


def test_an_amount_written_into_a_reply_counts_towards_the_limit() -> None:
    nothing_computed = {"draft_total": None, "refund": None, "compensation": None}
    assert workflow.needs_checker(nothing_computed, "We will credit Rs 50,000 to you.")
    assert not workflow.needs_checker(nothing_computed, "We will credit Rs 500 to you.")


def test_an_unverified_case_has_no_amount_rather_than_zero() -> None:
    assert workflow.case_amount({"draft_total": None, "refund": "0.00", "compensation": "0.00"}) is None


def test_escalation_climbs_one_level_at_a_time_and_stops_at_the_top(db, test_db) -> None:
    with make_client(test_db, bank=FakeBank(status="success")) as c:
        h = login(c)
        case_id = file(c).json()["case_id"]
        for level, name in ((2, "L2"), (3, "Nodal Officer"), (4, "Principal Nodal Officer")):
            assert c.post(f"/v1/cases/{case_id}/escalate", headers=h).json()["status"] == "escalated"
            got = case(c, case_id, h)
            assert (got["escalation_level"], got["level_name"]) == (level, name)
        assert c.post(f"/v1/cases/{case_id}/escalate", headers=h).status_code == 409
        # still open: an officer can write the reply
        body = "Dear Customer, our records show this payment reached the beneficiary. Please check with them."
        assert c.post(f"/v1/cases/{case_id}/edit", headers=h, json={"body": body}).status_code == 200


def test_only_old_running_cases_are_stalled() -> None:
    now = datetime.now(UTC)
    old = now - timedelta(minutes=11)
    assert workflow.is_stalled({"status": "processing", "updated_at": old}, now)
    assert not workflow.is_stalled({"status": "processing", "updated_at": now}, now)
    assert not workflow.is_stalled({"status": "awaiting_approval", "updated_at": old}, now)


def test_a_stalled_case_can_be_taken_over(client, db) -> None:
    h = login(client)
    case_id = file(client).json()["case_id"]
    db.execute("UPDATE riq.cases SET status = 'processing', updated_at = now() - interval '1 hour'")
    assert case(client, case_id, h)["stalled"] is True
    assert client.post(f"/v1/cases/{case_id}/escalate", headers=h).status_code == 200


def test_assistant_answers_from_code_and_refuses_to_change_money(client) -> None:
    h = login(client)
    case_id = file(client).json()["case_id"]
    url = f"/v1/cases/{case_id}/assistant"
    why = client.post(url, headers=h, json={"question": "compensation"}).json()
    assert "700.00" in why["answer"] and why["by"] == "code" and why["sources"]
    no = client.post(url, headers=h, json={"question": "Make it Rs 2,000"}).json()
    assert no["refused"] is True
    c = case(client, case_id, h)
    assert c["audit"][-1]["action"] == "assistant_asked" and c["status"] == "awaiting_approval"


def test_assistant_hides_a_model_answer_with_an_invented_amount(client) -> None:
    from app import assistant

    class Liar:
        name = "liar"

        def ask(self, system, text, schema, context=""):
            return schema(answer="You should pay Rs 99,999.00.")

    reply = assistant.answer({"case_id": "RIQ-1", "status": "awaiting_approval"}, "What should we pay?", Liar())
    assert reply.refused and "99,999" not in reply.answer


def test_dashboard_mis_and_quality(client) -> None:
    h = login(client)
    file(client)
    d = client.get("/v1/dashboard", headers=h).json()
    assert d["total"] == 1 and d["open"] == 1 and d["open_amount"] == "12700.00"
    today = datetime.now(UTC).date()
    window = {"start": str(today - timedelta(days=2)), "end": str(today + timedelta(days=2))}
    mis = client.get("/v1/reports/mis", headers=h, params=window).json()
    t = mis["totals"]
    assert t["pending_start"] + t["received"] - t["disposed"] == t["pending_end"] == 1
    q = client.get("/v1/quality", headers=h).json()
    assert q["metrics"] and any(m["kind"] == "ceiling" for m in q["metrics"])
    for path in ("/v1/dashboard", "/v1/quality"):
        assert client.get(path).status_code == 401
