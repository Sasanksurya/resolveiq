"""The single hosted container: forced safety settings, the demo's daily cap and second
login, no-database health check, and the idempotent bootstrap. No network, no Groq."""

from __future__ import annotations

import sys
import threading

import pytest
from app import bootstrap, mock_bank, production
from app.auth import hash_password
from app.config import get_settings
from app.db import CaseRepo, make_checkpointer_pool, make_pool
from app.migrate import ensure_role
from app.outbox_loop import start_outbox_loop
from app.runner import Pipeline
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.conninfo import conninfo_to_dict
from riq_pipeline.llm import LLMFailed

from tests.conftest import (
    BANK_KEY,
    PASSWORD,
    FakeBank,
    FakeLLM,
    FakeML,
    file,
    login,
    make_client,
    settings_for,
)

URL = "postgresql://owner:s3cret-pw@db.internal:5432/resolveiq"


# ---------- production environment ----------


def test_safety_settings_are_forced_not_defaulted() -> None:
    env = {"DATABASE_URL": URL, "NOTIFY_MODE": "live", "SMTP_APP_PASSWORD": "x", "WA_TOKEN": "x",
           "TELEGRAM_BOT_TOKEN": "x", "LLM_PROVIDER": "mock", "OLLAMA_ENABLED": "1", "DEMO_MODE": "0",
           "REDIS_URL": "redis://x", "TEST_CUSTOMER_EMAIL": "someone@real.test"}
    production.apply(env, roles_allowed=lambda url: True)
    assert (env["NOTIFY_MODE"], env["DEMO_MODE"], env["LLM_PROVIDER"], env["OLLAMA_ENABLED"]) == (
        "console", "1", "groq", "0")
    assert env["SMTP_APP_PASSWORD"] == env["WA_TOKEN"] == env["TELEGRAM_BOT_TOKEN"] == env["REDIS_URL"] == ""
    assert env["TEST_CUSTOMER_EMAIL"].endswith("@example.com")
    assert env["ML_BACKEND"] == "onnx" and env["DEMO_DAILY_CAP"] == "50"


def test_role_passwords_are_derived_from_the_database_password() -> None:
    a = production.apply({"DATABASE_URL": URL}, roles_allowed=lambda url: True)
    b = production.apply({"DATABASE_URL": URL.replace("db.internal", "db.external")}, roles_allowed=lambda url: True)
    assert a["RIQ_APP_DB_PASSWORD"] == b["RIQ_APP_DB_PASSWORD"] != a["MOCK_BANK_DB_PASSWORD"]  # server == seed run
    assert conninfo_to_dict(a["APP_DATABASE_URL"])["user"] == "riq_app"
    assert "s3cret-pw" not in a["RIQ_APP_DB_PASSWORD"] + a["DEDUP_HASH_KEY"]


def test_without_createrole_everything_logs_in_as_the_owner() -> None:
    values = production.apply({"DATABASE_URL": URL}, roles_allowed=lambda url: False)
    assert values["RIQ_APP_DB_USER"] == values["MOCK_BANK_DB_USER"] == "owner"


def test_production_needs_a_database_url() -> None:
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        production.apply({}, roles_allowed=lambda url: True)


# ---------- settings and API ----------


def test_demo_analyst_is_a_second_analyst_login(monkeypatch) -> None:
    hashed = hash_password(PASSWORD)
    for name, value in {"APP_DATABASE_URL": URL, "BANK_API_KEY": BANK_KEY, "JWT_SECRET": "j" * 40,
                        "ANALYST_USERNAME": "private", "ANALYST_PASSWORD_HASH": hashed, "MANAGER_USERNAME": "",
                        "DEMO_ANALYST_USERNAME": "demo", "DEMO_ANALYST_PASSWORD_HASH": hashed,
                        "APP_ENV": "production", "DEMO_MODE": "1", "DEMO_DAILY_CAP": "7"}.items():
        monkeypatch.setenv(name, value)
    settings = get_settings()
    assert [(a.username, a.role) for a in settings.accounts] == [("private", "analyst"), ("demo", "analyst")]
    assert settings.production and settings.demo_daily_cap == 7
    monkeypatch.setenv("DEMO_ANALYST_USERNAME", "private")
    with pytest.raises(RuntimeError, match="repeats"):
        get_settings()


def test_health_check_needs_no_database(client, monkeypatch) -> None:
    monkeypatch.setattr(client.app.state.repo, "pool", None)  # any query would now fail
    assert client.get("/v1/healthz").json() == {"status": "ok"}


def test_production_hides_docs_and_metrics(db, test_db, monkeypatch) -> None:
    monkeypatch.setattr("app.main.start_outbox_loop", lambda repo: lambda: None)
    with make_client(test_db, production=True) as client:
        for path in ("/docs", "/redoc", "/openapi.json", "/metrics"):
            assert client.get(path).status_code == 404, path
        assert client.get("/v1/healthz").status_code == 200


def test_production_warms_up_redaction_without_holding_up_startup(db, test_db, monkeypatch) -> None:
    started, release = threading.Event(), threading.Event()

    def slow_warm_up() -> None:
        started.set()
        release.wait(30)

    monkeypatch.setattr("app.main.warm_up_redaction", slow_warm_up)
    with make_client(test_db, production=True) as client:
        assert started.wait(5) and client.get("/v1/healthz").status_code == 200
        release.set()


def test_docs_and_metrics_stay_on_outside_production(client) -> None:
    assert client.get("/docs").status_code == 200 and client.get("/metrics").status_code == 200


class NoAssistantLLM(FakeLLM):
    """Drafts as usual; the case assistant gets "model unavailable" (still a used request)."""

    def ask(self, system, text, schema, context=""):
        if schema.__name__ == "LLMAnswer":
            raise LLMFailed("not here")
        return super().ask(system, text, schema, context)


def test_daily_cap_counts_complaints_and_questions_but_not_replays(db, test_db) -> None:
    with make_client(test_db, llm=NoAssistantLLM(), demo_daily_cap=2) as client:
        first = file(client, "cap-key-0001")
        assert first.status_code == 202
        auth = login(client)
        ask = f"/v1/cases/{first.json()['case_id']}/assistant"
        assert client.post(ask, headers=auth, json={"question": "Why this amount?"}).status_code == 200
        assert file(client, "cap-key-0002").status_code == 429
        assert client.post(ask, headers=auth, json={"question": "And now?"}).status_code == 429
        assert file(client, "cap-key-0001").status_code == 202  # a retry of an accepted complaint is free


def test_no_cap_without_demo_mode(client) -> None:
    for i in range(3):
        assert file(client, f"free-key-000{i}").status_code == 202


# ---------- bootstrap ----------


@pytest.fixture
def repo_and_pipeline(db, test_db):
    url = settings_for(test_db).app_database_url
    with make_pool(url) as pool, make_checkpointer_pool(url) as cp_pool:
        pool.open(wait=True, timeout=30)
        cp_pool.open(wait=True, timeout=30)
        repo = CaseRepo(pool)
        yield repo, Pipeline(repo, FakeBank(), FakeML(), FakeLLM(), PostgresSaver(cp_pool))


def test_demo_cases_are_created_once(repo_and_pipeline) -> None:
    repo, pipeline = repo_and_pipeline
    cases = bootstrap.demo_cases()
    assert bootstrap.create_demo_cases(repo, pipeline, cases) == len(cases) >= 5
    assert bootstrap.create_demo_cases(repo, pipeline, cases) == 0
    assert len(repo.list(None, 50)) == len(cases)
    assert repo.demo_usage_today() == 0  # seeding spends none of the visitors' allowance


def test_seeding_never_bypasses_maker_checker(repo_and_pipeline, monkeypatch) -> None:
    repo, pipeline = repo_and_pipeline
    monkeypatch.setenv("MAKER_CHECKER_LIMIT", "10000")
    case = {"key": "upi", "customer_id": 201, "txn_ref": "UPI684866618892",
            "text": "On 20 Nov 2026 I paid Rs 12,000 by UPI and it was never received.",
            "approve": {"refund": "12000.00", "compensation": "700.00"}}
    bootstrap.create_demo_cases(repo, pipeline, [case])
    assert repo.list(None, 5)[0]["status"] == "awaiting_approval"
    monkeypatch.setenv("MAKER_CHECKER_LIMIT", "100000")
    stored = repo.get(repo.list(None, 5)[0]["case_id"])
    assert not bootstrap.approve_if_expected(pipeline, stored, {"refund": "1.00", "compensation": "0.00"})
    assert bootstrap.approve_if_expected(pipeline, stored, case["approve"])
    assert repo.get(stored["case_id"])["status"] == "approved"


def test_fingerprint_changes_with_the_inputs(tmp_path) -> None:
    (tmp_path / "config").mkdir()
    clauses = tmp_path / "config" / "rbi_clauses.yaml"
    clauses.write_text("a: 1")
    first = bootstrap.fingerprint({}, tmp_path)
    assert bootstrap.fingerprint({}, tmp_path) == first
    assert bootstrap.fingerprint({"RIQ_APP_DB_PASSWORD": "rotated"}, tmp_path) != first
    clauses.write_text("a: 2")
    assert bootstrap.fingerprint({}, tmp_path) != first


def test_fingerprint_is_stored_and_replaced(db) -> None:
    db.execute("DROP TABLE IF EXISTS riq.bootstrap")
    assert bootstrap.stored_fingerprint(db) is None
    bootstrap.store_fingerprint(db, "one")
    bootstrap.store_fingerprint(db, "two")
    assert bootstrap.stored_fingerprint(db) == "two"
    db.execute("DROP TABLE riq.bootstrap")


# ---------- the in-process mock bank and outbox ----------


def test_loading_the_mock_bank_leaves_the_gateways_app_package_alone() -> None:
    ours = sys.modules["app"], sys.modules["app.config"]
    bank = mock_bank.load()
    assert bank.title == "ResolveIQ Mock Bank"
    assert any(getattr(r, "path", "") == "/customers/{customer_id}" for r in bank.routes)
    assert (sys.modules["app"], sys.modules["app.config"]) == ours


def test_outbox_loop_runs_and_stops_and_survives_errors() -> None:
    calls, twice = [], threading.Event()

    class Sender:
        def run_once(self):
            calls.append(1)
            if len(calls) == 2:
                twice.set()
            raise RuntimeError("database blip")

    stop = start_outbox_loop(None, interval_s=0.01, sender=Sender())
    assert twice.wait(5)
    stop()
    after = len(calls)
    assert not threading.Event().wait(0.05) and len(calls) == after


# ---------- a database user that is not a superuser ----------


def test_owner_without_createrole_keeps_its_own_role(db) -> None:
    ensure_role(db, db.info.user, "ignored")  # ALTER ROLE on itself would be refused on such a host
