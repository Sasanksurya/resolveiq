"""Gateway API end to end (fakes for bank, ml-service and LLM; real Postgres + checkpointer)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import psycopg
import pytest
from app.auth import hash_password
from app.config import Account
from app.main import create_app
from fastapi.testclient import TestClient
from riq_pipeline.llm import ManualReplyNeeded

from tests.conftest import (
    BANK_KEY,
    PASSWORD,
    TEST_ROLE,
    TEST_ROLE_PW,
    UPI_TEXT,
    FakeBank,
    FakeLLM,
    file,
    login,
    make_client,
    settings_for,
)


def case(client, case_id, headers):
    return client.get(f"/v1/cases/{case_id}", headers=headers).json()


# ---------- intake ----------


def test_complaint_reaches_awaiting_approval_with_facts_and_cited_draft(client) -> None:
    r = file(client)
    assert r.status_code == 202 and r.json()["status"] == "received"
    c = case(client, r.json()["case_id"], login(client))
    assert c["status"] == "awaiting_approval" and c["rbi_category"] == "DIGITAL_BANKING"
    assert c["verified"]["refund"] == "12000.00" and c["verified"]["compensation"] == "700.00"
    assert c["draft"]["status"] == "drafted" and "TAT2019-UPI-4A" in c["draft"]["draft"]["citations"]
    assert c["urgency"] == "high"
    assert [a["action"] for a in c["audit"]] == ["received", "redacted", "classified", "deduplicated", "verified",
                                                 "retrieved", "drafted", "awaiting_approval"]


def test_only_redacted_text_is_stored_anywhere(client, db) -> None:
    case_id = file(client).json()["case_id"]
    c = case(client, case_id, login(client))
    assert "Sasank Test" not in c["redacted_text"] and "<PERSON_1>" in c["redacted_text"]
    assert c["redaction_counts"] == {"PERSON": 1, "UPI_ID": 1}
    for table in ("riq.cases", "riq.audit_log", "riq_graph.checkpoint_blobs", "riq_graph.checkpoint_writes",
                  "riq_graph.checkpoints"):
        dump = db.execute(f"SELECT string_agg(t::text, ' ') FROM {table} t").fetchone()[0] or ""
        assert "Sasank" not in dump and "freshmart.store@okaxis" not in dump, table


def test_case_list_shows_the_rbi_deadline_and_days_late(client) -> None:
    file(client)
    [row] = client.get("/v1/cases", headers=login(client)).json()
    assert row["mistake_type"] == "UPI_FAILED_NO_CREDIT"
    assert row["rbi_deadline"] == "2026-11-21" and row["delay_days"] == 7


def test_same_idempotency_key_and_body_returns_the_same_case(client) -> None:
    first, second = file(client), file(client)
    assert second.status_code == 202 and second.json()["case_id"] == first.json()["case_id"]
    assert second.json()["duplicate_request"] is True
    assert len(client.get("/v1/cases", headers=login(client)).json()) == 1


def test_same_key_with_a_different_body_is_409(client) -> None:
    file(client)
    assert file(client, text=UPI_TEXT + " Please hurry.").status_code == 409


@pytest.mark.parametrize(("headers", "code"), [
    ({"Idempotency-Key": "idem-key-0001"}, 401),
    ({"X-API-Key": "wrong-key", "Idempotency-Key": "idem-key-0001"}, 401),
    ({"X-API-Key": BANK_KEY}, 422),
    ({"X-API-Key": BANK_KEY, "Idempotency-Key": "short"}, 422),
])
def test_complaint_needs_api_key_and_idempotency_key(client, headers, code) -> None:
    r = client.post("/v1/complaints", headers=headers, json={"customer_id": 201, "text": UPI_TEXT})
    assert r.status_code == code


def test_unknown_fields_and_bad_refs_are_rejected(client) -> None:
    h = {"X-API-Key": BANK_KEY, "Idempotency-Key": "idem-key-0002"}
    assert client.post("/v1/complaints", headers=h, json={"customer_id": 201, "text": UPI_TEXT,
                                                          "refund": 500000}).status_code == 422
    assert client.post("/v1/complaints", headers=h, json={"customer_id": 201, "text": UPI_TEXT,
                                                          "txn_ref": "x'; drop"}).status_code == 422


# ---------- auth ----------


def test_console_endpoints_need_a_valid_token(client) -> None:
    assert client.get("/v1/cases").status_code == 401
    assert client.get("/v1/cases", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    expired = jwt.encode({"sub": "asha", "role": "analyst", "exp": datetime.now(UTC) - timedelta(minutes=1)},
                         "j" * 40, algorithm="HS256")
    assert client.get("/v1/cases", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    bank_role = jwt.encode({"sub": "x", "role": "bank", "exp": datetime.now(UTC) + timedelta(minutes=5)},
                           "j" * 40, algorithm="HS256")
    assert client.get("/v1/cases", headers={"Authorization": f"Bearer {bank_role}"}).status_code == 403
    assert client.get("/v1/cases", headers={"X-API-Key": BANK_KEY}).status_code == 401  # bank key can't read


def test_login(client) -> None:
    assert client.post("/v1/auth/login", json={"username": "asha", "password": "wrong"}).status_code == 401
    assert client.post("/v1/auth/login", json={"username": "nobody", "password": PASSWORD}).status_code == 401
    ok = client.post("/v1/auth/login", json={"username": "meera", "password": PASSWORD}).json()
    assert ok["role"] == "manager" and ok["expires_in"] == 3600


def test_usernames_may_hold_any_letters() -> None:
    """Comparing text with accents or Indian scripts used to crash the login (500). Needs no database."""
    accounts = (Account("asha", hash_password(PASSWORD), "analyst"), Account("आशा", hash_password(PASSWORD), "manager"))
    client = TestClient(create_app(settings_for("postgresql://unused", accounts=accounts)))

    def login_status(user: str, password: str = PASSWORD) -> int:
        return client.post("/v1/auth/login", json={"username": user, "password": password}).status_code

    assert login_status("ashá") == 401 and login_status("आशा", "wrong") == 401
    assert login_status("आशा") == 200 and login_status("asha") == 200


def test_rate_limits(db, test_db) -> None:
    with make_client(test_db, rate_login="2/minute", rate_complaints="2/minute") as c:
        codes = [c.post("/v1/auth/login", json={"username": "asha", "password": "x"}).status_code for _ in range(3)]
        assert codes == [401, 401, 429]
        codes = [file(c, key=f"idem-key-rate-{i}").status_code for i in range(3)]
        assert codes == [202, 202, 429]


# ---------- routing to needs_human ----------


@pytest.mark.parametrize(("kwargs", "reason"), [
    ({"bank": FakeBank(status="success")}, "not verified"),
    ({"llm": FakeLLM(ManualReplyNeeded(["qwen: timeout", "gpt-oss: timeout"]))}, "needs manual reply"),
])
def test_problem_cases_land_in_needs_human(db, test_db, kwargs, reason) -> None:
    with make_client(test_db, **kwargs) as c:
        c_json = case(c, file(c).json()["case_id"], login(c))
    assert c_json["status"] == "needs_human"
    assert any(reason in r for r in c_json["needs_human_reasons"])


def test_refiling_the_same_complaint_with_a_new_key_is_flagged_duplicate(client) -> None:
    first = file(client, key="idem-key-A001").json()["case_id"]
    second = file(client, key="idem-key-B001").json()["case_id"]
    c = case(client, second, login(client))
    assert second != first and c["status"] == "needs_human"
    assert c["dedup"]["status"] == "exact_duplicate" and c["dedup"]["duplicate_of"] == first


def test_reworded_refiling_without_a_ref_is_a_possible_duplicate_on_facts(client, db) -> None:
    first = file(client, key="idem-key-C001", txn_ref=None).json()["case_id"]
    stored = db.execute("SELECT dedup_facts FROM riq.cases WHERE case_id = %s", (first,)).fetchone()[0]
    assert stored["amounts"] == ["12000.00"] and stored["dates"] == ["2026-11-20"]   # saved at intake
    assert stored["ids"] and "freshmart" not in str(stored)                           # identifier only hashed
    reworded = "20/11/2026 ko freshmart.store@okaxis ko INR 12000 bheje, paise kat gaye par unko mile nahi."
    second = file(client, key="idem-key-D001", text=reworded, txn_ref=None).json()["case_id"]
    c = case(client, second, login(client))
    assert c["dedup"]["status"] == "possible_duplicate" and c["dedup"]["duplicate_of"] == first
    assert c["dedup"]["matches"][0]["reason"] == "both"   # the fake embeddings are identical, so cosine fires too


# ---------- decisions ----------


def test_approve_resumes_the_graph_and_audits(client) -> None:
    h = login(client)
    case_id = file(client).json()["case_id"]
    r = client.post(f"/v1/cases/{case_id}/approve", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "approved"
    c = case(client, case_id, h)
    assert c["decided_by"] == "asha" and c["final_reply"].startswith("Dear Customer")
    last = c["audit"][-1]
    assert last["action"] == "approved" and last["actor"] == "asha"
    assert last["before"]["status"] == "awaiting_approval" and last["after"]["status"] == "approved"
    assert client.post(f"/v1/cases/{case_id}/approve", headers=h).status_code == 409  # only once


def test_edit_is_checked_by_the_same_guardrails(client) -> None:
    h = login(client, "meera")
    case_id = file(client).json()["case_id"]
    good = case(client, case_id, h)["draft"]["draft"]["body"]
    bad = client.post(f"/v1/cases/{case_id}/edit", headers=h, json={"body": good.replace("Rs 700.00", "Rs 900.00")})
    assert bad.status_code == 422 and "Rs 900.00" in str(bad.json())
    ok = client.post(f"/v1/cases/{case_id}/edit", headers=h, json={"body": good + " We apologise again."})
    assert ok.json()["status"] == "edited_and_approved"
    assert case(client, case_id, h)["final_reply"].endswith("We apologise again.")


def test_needs_human_case_can_be_escalated_but_not_approved(db, test_db) -> None:
    with make_client(test_db, bank=FakeBank(status="success")) as c:
        h = login(c)
        case_id = file(c).json()["case_id"]
        assert c.post(f"/v1/cases/{case_id}/approve", headers=h).status_code == 409
        r = c.post(f"/v1/cases/{case_id}/escalate", headers=h, json={"note": "call the customer"})
        assert r.json()["status"] == "escalated"
        assert case(c, case_id, h)["audit"][-1]["after"]["decision"]["note"] == "call the customer"


def test_a_case_paused_by_one_app_instance_is_resumed_by_another(db, test_db) -> None:
    """The checkpoint lives in Postgres, so a restart (new pools, new graph) can still approve."""
    with make_client(test_db) as first:
        case_id = file(first).json()["case_id"]
    with make_client(test_db) as second:
        r = second.post(f"/v1/cases/{case_id}/approve", headers=login(second))
    assert r.json()["status"] == "approved"


def test_unknown_case_is_404(client) -> None:
    assert client.get("/v1/cases/RIQ-0", headers=login(client)).status_code == 404


# ---------- the audit log is append-only for the app role ----------


def test_app_role_cannot_change_or_delete_audit_rows(client, test_db) -> None:
    file(client)
    from psycopg.conninfo import make_conninfo

    with psycopg.connect(make_conninfo(test_db, user=TEST_ROLE, password=TEST_ROLE_PW)) as conn:
        for stmt in ("UPDATE riq.audit_log SET action = 'x'", "DELETE FROM riq.audit_log",
                     "TRUNCATE riq.audit_log"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(stmt)
            conn.rollback()
