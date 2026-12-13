"""Make a database ready for the hosted demo. Safe to run any number of times.

    python -m app.bootstrap            # uses DATABASE_URL (admin); app.render runs it in a thread

1. If nothing has changed since the last completed run (a fingerprint of the SQL, the
   clauses and the role passwords), stop there. That keeps a cold start short.
2. Otherwise: seed the mock bank (only if it is empty: seed.py rebuilds its schema),
   run the migrations (which enable pgvector), index the RBI clauses and create the
   demo cases (only the missing ones: each has its own idempotency key).

A Postgres advisory lock stops two runs (a deploy and seed_render.sh) from overlapping.
Heavy imports are inside the functions, so step 1 costs almost nothing.
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import psycopg
import yaml

from app import production

log = logging.getLogger("riq.bootstrap")
SERVICES = Path(__file__).resolve().parents[2]
ROOT = SERVICES.parent
MOCK_BANK = SERVICES / "mock-bank"
DEMO_CASES = ROOT / "config" / "demo_cases.yaml"
DEMO_CLIENT = "demo-seed"
LOCK_ID = 7_462_001  # any fixed number: pg_advisory_lock key for this script
INPUTS = ("services/gateway-api/sql/*.sql", "services/pipeline-worker/sql/**/*.sql",
          "services/mock-bank/sql/*.sql", "services/mock-bank/seed.py", "services/mock-bank/plant.py",
          "config/rbi_clauses.yaml", "config/demo_cases.yaml")


def fingerprint(env: dict[str, str] | None = None, root: Path = ROOT) -> str:
    env = os.environ if env is None else env
    digest = hashlib.sha256()
    for pattern in INPUTS:
        for path in sorted(root.glob(pattern)):
            digest.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes())
    for name in ("RIQ_APP_DB_USER", "RIQ_APP_DB_PASSWORD", "MOCK_BANK_DB_USER", "MOCK_BANK_DB_PASSWORD"):
        digest.update(env.get(name, "").encode() + b"\0")
    return digest.hexdigest()


def stored_fingerprint(conn: psycopg.Connection) -> str | None:
    if conn.execute("SELECT to_regclass('riq.bootstrap')").fetchone()[0] is None:
        return None
    row = conn.execute("SELECT fingerprint FROM riq.bootstrap").fetchone()
    return row[0] if row else None


def store_fingerprint(conn: psycopg.Connection, value: str) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS riq.bootstrap (singleton BOOLEAN PRIMARY KEY DEFAULT true CHECK (singleton), "
                 "fingerprint TEXT NOT NULL, at TIMESTAMPTZ NOT NULL DEFAULT now())")
    conn.execute("INSERT INTO riq.bootstrap (fingerprint) VALUES (%s) "
                 "ON CONFLICT (singleton) DO UPDATE SET fingerprint = EXCLUDED.fingerprint, at = now()", (value,))


def bank_is_empty(conn: psycopg.Connection) -> bool:
    if conn.execute("SELECT to_regclass('bank.customers')").fetchone()[0] is None:
        return True
    return conn.execute("SELECT NOT EXISTS (SELECT 1 FROM bank.customers)").fetchone()[0]


def seed_bank(conn: psycopg.Connection) -> None:
    """Run the mock bank's own seed.py (a separate process, so its memory is returned)."""
    if not bank_is_empty(conn):
        log.info("mock bank already seeded")
        return
    log.info("seeding the mock bank")
    args = [sys.executable, "seed.py"]
    if os.environ["MOCK_BANK_DB_USER"] == conn.info.user:
        args.append("--no-role")
    subprocess.run(args, cwd=MOCK_BANK, check=True)


def prepare_schema(admin_url: str) -> None:
    from riq_pipeline.index_rbi import connect, index
    from riq_pipeline.ml_client import MLClient
    from riq_pipeline.rbi_clauses import load_clauses

    from app.migrate import ensure_role, migrate

    migrate(admin_url)
    if os.environ["MOCK_BANK_DB_USER"] != os.environ["RIQ_APP_DB_USER"]:  # keeps its password current
        with psycopg.connect(admin_url, autocommit=True) as conn:
            ensure_role(conn, os.environ["MOCK_BANK_DB_USER"], os.environ["MOCK_BANK_DB_PASSWORD"])
    with connect(admin_url) as conn:
        log.info("RBI clauses: %s", index(conn, MLClient.from_env(), load_clauses()))


def demo_cases(path: Path = DEMO_CASES) -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["cases"]


def create_demo_cases(repo, pipeline, cases: list[dict]) -> int:
    """File and run each demo case that is not there yet; returns how many are new.

    They go straight to the pipeline (no HTTP, no daily-cap use). A case marked
    `approve` is approved only if code computed exactly the expected amounts and the reply
    is small enough not to need a second person (maker-checker is never bypassed).
    """
    from riq_pipeline.dedup_facts import extract_facts
    from riq_pipeline.redact import redact

    new = 0
    for case in cases:
        key, digest = f"demo-{case['key']}", hashlib.sha256(case["text"].encode()).hexdigest()
        if repo.find_idempotent(DEMO_CLIENT, key):
            continue
        redacted, facts = redact(case["text"]), extract_facts(case["text"]).model_dump()
        case_id, _ = repo.create_case(DEMO_CLIENT, key, digest, case["customer_id"], case.get("txn_ref"),
                                      redacted.text, redacted.counts, facts)
        stored = repo.get(case_id)
        pipeline.start(case_id, case["customer_id"], case.get("txn_ref"), redacted.text,
                       stored["created_at"].isoformat(), facts)  # never raises
        new += 1
        done = repo.get(case_id)
        log.info("demo case %s: %s", case_id, done["status"])
        if case.get("approve"):
            approve_if_expected(pipeline, done, case["approve"])
    return new


def approve_if_expected(pipeline, case: dict, expected: dict) -> bool:
    from app import workflow

    verified = case.get("verified") or {}
    draft = (case.get("draft") or {}).get("draft") or {}
    if (case["status"] != "awaiting_approval" or not draft.get("body")
            or str(verified.get("refund")) != expected["refund"]
            or str(verified.get("compensation")) != expected["compensation"]
            or workflow.needs_checker(case, draft["body"])):
        log.warning("demo case %s left for a human: not as expected", case["case_id"])
        return False
    pipeline.decide(case["case_id"], {"action": "approve", "by": DEMO_CLIENT, "body": draft["body"]})
    return True


def seed_demo_cases(admin_url: str, serve_bank: Callable[[], object] | None = None) -> None:
    from langgraph.checkpoint.postgres import PostgresSaver

    from app import mock_bank
    from app.db import CaseRepo, make_checkpointer_pool, make_pool
    from app.main import build_pipeline

    url = os.environ["APP_DATABASE_URL"]
    with psycopg.connect(admin_url, autocommit=True) as conn:
        if conn.execute("SELECT NOT EXISTS (SELECT 1 FROM riq.cases)").fetchone()[0]:
            conn.execute("SELECT setval('riq.case_seq', 10001, true)")  # first demo case is RIQ-10002
    server = None
    if serve_bank:
        serve_bank()  # the server's own mock bank, which stays up
    else:
        server = mock_bank.start(production.MOCK_BANK_PORT)
    try:
        with make_pool(url) as pool, make_checkpointer_pool(url) as cp_pool:
            pool.open(wait=True, timeout=30)
            cp_pool.open(wait=True, timeout=30)
            repo = CaseRepo(pool)
            pipeline = build_pipeline(None, repo, PostgresSaver(cp_pool))
            log.info("demo cases created: %d", create_demo_cases(repo, pipeline, demo_cases()))
    finally:
        if server:
            server.should_exit = True


def up_to_date(admin_url: str) -> bool:
    with psycopg.connect(admin_url, autocommit=True) as conn:
        return stored_fingerprint(conn) == fingerprint()


def bootstrap(admin_url: str, serve_bank: Callable[[], object] | None = None) -> str:
    """Returns 'up_to_date', 'done', or 'done_without_demo_cases' (no GROQ_API_KEY).

    Inside the server, `serve_bank` starts its mock bank once the bank's data exists."""
    want = fingerprint()
    with psycopg.connect(admin_url, autocommit=True) as conn:
        if stored_fingerprint(conn) == want:
            return "up_to_date"
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))  # released when conn closes
        if stored_fingerprint(conn) == want:
            return "up_to_date"
        if os.environ["RIQ_APP_DB_USER"] == conn.info.user:
            log.warning("this database user cannot create roles: the app runs as the owner")
        seed_bank(conn)
        prepare_schema(admin_url)
        if not os.environ.get("GROQ_API_KEY", "").strip():
            log.warning("GROQ_API_KEY is not set: demo cases skipped (the server creates them)")
            return "done_without_demo_cases"
        seed_demo_cases(admin_url, serve_bank)
        store_fingerprint(conn, want)
    return "done"


def main() -> None:
    from riq_pipeline.config import load_env
    from riq_pipeline.logjson import setup_logging

    setup_logging("bootstrap")
    load_env()  # a local .env (seed_render.sh); the container has none
    admin_url = os.environ.get("DATABASE_URL", "").strip()
    if not admin_url:
        raise SystemExit("DATABASE_URL is not set")
    production.apply()
    print(f"bootstrap: {bootstrap(admin_url)}")


if __name__ == "__main__":
    main()
