"""Gateway tests run against a throwaway Postgres database (resolveiq_test), created
and dropped per test session with the admin DATABASE_URL. The app connects as a
separate test role, exactly like production connects as the app role. Bank, ml-service
and LLM are fakes, so no network or Groq quota is used.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import date, datetime

import psycopg
import pytest
from app.auth import hash_password
from app.config import Account, Settings, load_repo_env
from app.main import create_app
from app.runner import Pipeline
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from riq_pipeline.bank_client import BankNotFound
from riq_pipeline.draft import Draft
from riq_pipeline.ml_client import ModelPrediction, ModelScore
from riq_pipeline.money import IST
from riq_pipeline.schemas import Account as BankAccount
from riq_pipeline.schemas import Customer, Transaction

TEST_DB = "resolveiq_test"
TEST_ROLE, TEST_ROLE_PW = "riq_app_test", "test-only-password-not-secret"
BANK_KEY = "test-bank-key-0123456789"
PASSWORD = "correct horse battery"
UPI_REF = "UPI684866618892"
UPI_TEXT = ("My name is Sasank Test. On 20 Nov 2026 I paid Rs 12,000 by UPI to freshmart.store@okaxis "
            f"(ref {UPI_REF}). The amount was debited but the merchant says it was never received.")


# ---------- fakes ----------


class FakeBank:
    def __init__(self, status: str = "pending") -> None:
        self.status = status

    def get_customer(self, customer_id: int) -> Customer:
        if customer_id != 201:
            raise BankNotFound(str(customer_id))
        return Customer(id=201, accounts=[BankAccount(id=305, account_number="123456789012",
                                                      account_type="savings", balance="50000.00")], loans=[])

    def _txn(self) -> Transaction:
        return Transaction(id=1, txn_ref=UPI_REF, account_id=305, loan_id=None, channel="UPI", direction="debit",
                           amount="12000.00", status=self.status, counterparty="freshmart.store@okaxis",
                           description="UPI paid to freshmart.store@okaxis", created_at=datetime(2026, 11, 20, 14, 5, tzinfo=IST))

    def get_transaction(self, txn_ref: str) -> Transaction:
        if txn_ref != UPI_REF:
            raise BankNotFound(txn_ref)
        return self._txn()

    def iter_transactions(self, account_id: int):
        yield self._txn()


class FakeML:
    def classify(self, text):
        return ModelPrediction(product="Money transfer, virtual currency, or money service",
                               rbi_category="DIGITAL_BANKING", confidence=0.95,
                               top=[ModelScore(product="m", rbi_category="DIGITAL_BANKING", probability=0.95)])

    def embed(self, texts):
        return [[0.05] * 384 for _ in texts]

    def rerank(self, query, passages):
        return [5.0 if "UPI." in p else 0.0 for p in passages]


GOOD_DRAFT = Draft(
    body=("Dear Customer, your UPI payment of 20 November 2026 was debited but not credited and was not "
          "reversed by 21 November 2026. We will credit Rs 12,000.00 plus compensation of Rs 700.00, a total "
          "of Rs 12,700.00, by 29 November 2026. If you are not satisfied you may escalate to the RBI Ombudsman."),
    citations=["TAT2019-UPI-4A", "IOS2026-ESCALATION"], resolution_steps=["Credit the customer."],
    deadline=date(2026, 11, 29))


class FakeLLM:
    name = "fake-llm"

    def __init__(self, answer=GOOD_DRAFT) -> None:
        self.answer = answer

    def ask(self, system, text, schema, context=""):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


# ---------- database ----------


@pytest.fixture(scope="session")
def admin_url() -> str:
    load_repo_env()
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL not set")
    return url


@pytest.fixture(scope="session")
def test_db(admin_url: str):
    from app.migrate import migrate
    from riq_pipeline.index_rbi import connect, index
    from riq_pipeline.rbi_clauses import load_clauses

    try:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {TEST_DB}")
    except psycopg.OperationalError as exc:
        pytest.skip(f"database not reachable: {exc}")
    url = make_conninfo(admin_url, dbname=TEST_DB)
    saved = {k: os.environ.get(k) for k in ("RIQ_APP_DB_USER", "RIQ_APP_DB_PASSWORD")}
    os.environ.update(RIQ_APP_DB_USER=TEST_ROLE, RIQ_APP_DB_PASSWORD=TEST_ROLE_PW)
    try:
        migrate(url)
        with connect(url) as conn:
            index(conn, FakeML(), load_clauses())
        yield url
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")


@pytest.fixture
def db(test_db: str):
    """Admin connection to the test DB; tables are emptied before each test."""
    with psycopg.connect(test_db, autocommit=True) as conn:
        conn.execute("TRUNCATE riq.audit_log, riq.idempotency_keys, riq.cases CASCADE")
        conn.execute("TRUNCATE riq_graph.checkpoints, riq_graph.checkpoint_blobs, riq_graph.checkpoint_writes")
        yield conn


# ---------- app ----------


def settings_for(test_db: str, **overrides) -> Settings:
    base = dict(app_database_url=make_conninfo(test_db, user=TEST_ROLE, password=TEST_ROLE_PW),
                bank_api_key=BANK_KEY, jwt_secret="j" * 40,
                accounts=(Account("asha", hash_password(PASSWORD), "analyst"),
                          Account("meera", hash_password(PASSWORD), "manager")),
                rate_complaints="1000/minute", rate_login="1000/minute")
    return Settings(**(base | overrides))


@contextmanager
def make_client(test_db: str, bank=None, llm=None, **overrides):
    def factory(settings, repo, checkpointer):
        return Pipeline(repo, bank or FakeBank(), FakeML(), llm or FakeLLM(), checkpointer)

    with TestClient(create_app(settings_for(test_db, **overrides), factory)) as client:
        yield client


@pytest.fixture(autouse=True)
def as_of(monkeypatch):
    monkeypatch.setenv("VERIFY_AS_OF_DATE", "2026-11-28")
    # The shared fixture case is Rs 12,700. Tests of delivery and approval mechanics use one
    # person; maker-checker is tested at the real limit in test_workflow.py.
    monkeypatch.setenv("MAKER_CHECKER_LIMIT", "100000")


@pytest.fixture
def client(db, test_db):
    with make_client(test_db) as c:
        yield c


def file(client: TestClient, key: str = "idem-key-0001", text: str = UPI_TEXT, txn_ref: str | None = UPI_REF,
         customer_id: int = 201, api_key: str = BANK_KEY):
    return client.post("/v1/complaints", headers={"X-API-Key": api_key, "Idempotency-Key": key},
                       json={"customer_id": customer_id, "text": text, "txn_ref": txn_ref})


def login(client: TestClient, user: str = "asha") -> dict:
    token = client.post("/v1/auth/login", json={"username": user, "password": PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}
