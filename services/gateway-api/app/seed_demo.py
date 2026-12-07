"""Recreate demo case RIQ-10002 on a fresh database, or check that it is still as expected.

    uv run python -m app.seed_demo            # create it if missing, else check it (never changes it)
    uv run python -m app.seed_demo --check    # only check; exit 1 if it is missing or different

RIQ-10002 is the case the gates and the restore drill fingerprint ("RIQ-10002 unchanged").
It is the golden set's G021: customer 33 paid Rs 16,949.82 by UPI on 20 Nov 2026, was
debited, and the payee was never credited. The bank owes the refund plus Rs 700.00
compensation (7 days late x Rs 100, RBI TAT 2019, as of 2026-11-28).

How it is made: the complaint goes through the real gateway and pipeline (redact, classify,
verify against the mock bank, retrieve, draft with Groq), then the analyst approves it through
the API. The amounts are computed by the pipeline's Python code and checked here against
bank_eval.answer_key before approving; if anything differs, the case is left for a human and
this exits 1. Once approved it is frozen: the API refuses approve/edit/escalate on an approved
case, the audit log is append-only, and this script never writes to an existing case.

Needs: the compose stack up with VERIFY_AS_OF_DATE=2026-11-28, the mock bank seeded,
`app.migrate` run, a GROQ_API_KEY, and a database whose case ids have not passed 10002
(on a fresh one, RIQ-10001 is skipped so the demo case gets its documented id).
The analyst's token is signed here with JWT_SECRET (the script already runs with the admin
DATABASE_URL), so no plain password is needed.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

import httpx
import psycopg
from psycopg.rows import dict_row

from app.auth import User, issue_token
from app.config import get_settings, load_repo_env

CASE_ID = "RIQ-10002"
CASE_NUMBER = 10002
IDEMPOTENCY_KEY = "demo-riq-10002"
AS_OF_DATE = "2026-11-28"
SETTLED = {"awaiting_approval", "needs_human"}


@dataclass(frozen=True)
class DemoCase:
    """What RIQ-10002 must look like. Amounts are Python Decimals from the answer key, never an LLM."""

    customer_id: int = 33
    txn_ref: str = "UPI196001338908"
    text: str = ("On 20/11/2026 I paid Rs. 16,949.82/- by UPI to isaac229@oksbi. The money was debited from "
                 "my account but the receiver says it was never credited. Please reverse it.")
    rbi_category: str = "DIGITAL_BANKING"
    mistake_type: str = "UPI_FAILED_NO_CREDIT"
    txn_date: str = "2026-11-20"
    delay_days: int = 7
    refund: Decimal = Decimal("16949.82")
    compensation: Decimal = Decimal("700.00")
    clause_id: str = "TAT2019-UPI-4A"


DEMO = DemoCase()
AUDIT_STEPS = ("received", "redacted", "classified", "deduplicated", "verified", "retrieved", "drafted",
               "awaiting_approval", "approved")
FINGERPRINT_SQL = (  # the same query the stage 6-9 gates and the incident drill use
    "SELECT (SELECT md5(c::text) FROM riq.cases c WHERE case_id = %(id)s) || ':' || "
    "(SELECT count(*) || ':' || md5(string_agg(a::text, '|' ORDER BY id)) FROM riq.audit_log a "
    "WHERE case_id = %(id)s) AS fp")


class SeedError(RuntimeError):
    """Stops the seed with a message for the operator; nothing is approved."""


# ---------- pure checks ----------


def next_case_number(last_value: int, is_called: bool) -> int:
    """The id nextval('riq.case_seq') would hand out next."""
    return last_value + 1 if is_called else last_value


def sequence_target(next_number: int) -> int | None:
    """Value for setval(..., is_called => true) so the next case is RIQ-10002; None if already there."""
    if next_number == CASE_NUMBER:
        return None
    if next_number < CASE_NUMBER:
        return CASE_NUMBER - 1
    raise SeedError(f"case ids have already passed {CASE_ID} (next would be RIQ-{next_number}), so the demo "
                    "case can't get its documented id. Recreate it on a fresh database.")


def problems_before_approval(case: dict[str, Any], demo: DemoCase = DEMO) -> list[str]:
    """Reasons not to approve: the case must be the expected one, with the answer-key amounts."""
    found = []
    if case.get("status") != "awaiting_approval":
        found.append(f"status is {case.get('status')!r} (reasons {case.get('needs_human_reasons')}), "
                     "want 'awaiting_approval'")
    found += _fact_problems(case, demo)
    draft = (case.get("draft") or {}).get("draft") or {}
    if demo.clause_id not in (draft.get("citations") or []):
        found.append(f"draft cites {draft.get('citations')}, want {demo.clause_id}")
    return found


def problems_after_approval(case: dict[str, Any], analyst: str, demo: DemoCase = DEMO) -> list[str]:
    """Differences from the frozen, approved state."""
    found = [] if case.get("status") == "approved" else [f"status is {case.get('status')!r}, want 'approved'"]
    found += _fact_problems(case, demo)
    if case.get("decided_by") != analyst:
        found.append(f"decided_by is {case.get('decided_by')!r}, want {analyst!r}")
    if not case.get("final_reply"):
        found.append("no final reply")
    actions = [a["action"] for a in case.get("audit") or []]
    missing = [s for s in AUDIT_STEPS if s not in actions]
    if missing:
        found.append(f"audit trail is missing {missing}")
    return found


def _fact_problems(case: dict[str, Any], demo: DemoCase) -> list[str]:
    v = case.get("verified") or {}
    got = {"customer_id": case.get("customer_id"), "txn_ref": case.get("txn_ref"),
           "rbi_category": case.get("rbi_category"), "mistake_type": v.get("mistake_type"),
           "txn_date": v.get("txn_date"), "as_of_date": v.get("as_of_date"), "delay_days": v.get("delay_days"),
           "refund": _money(v.get("refund")), "compensation": _money(v.get("compensation"))}
    want = {"customer_id": demo.customer_id, "txn_ref": demo.txn_ref, "rbi_category": demo.rbi_category,
            "mistake_type": demo.mistake_type, "txn_date": demo.txn_date, "as_of_date": AS_OF_DATE,
            "delay_days": demo.delay_days, "refund": demo.refund, "compensation": demo.compensation}
    return [f"{k} is {got[k]!r}, want {want[k]!r}" for k in want if got[k] != want[k]]


def _money(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


# ---------- database (admin) ----------


class Database:
    def __init__(self, admin_url: str) -> None:
        self.url = admin_url

    def _query(self, sql: str, params: dict | tuple = ()) -> dict | None:
        with psycopg.connect(self.url, row_factory=dict_row) as conn:
            return conn.execute(sql, params).fetchone()

    def case_exists(self) -> bool:
        return self._query("SELECT 1 FROM riq.cases WHERE case_id = %s", (CASE_ID,)) is not None

    def answer_key(self, txn_ref: str) -> dict | None:
        return self._query("SELECT txn_date::text, delay_days, refund_amount, compensation_amount, category "
                           "FROM bank_eval.answer_key WHERE txn_ref = %s", (txn_ref,))

    def point_sequence_at_demo_case(self) -> None:
        with psycopg.connect(self.url, row_factory=dict_row) as conn, conn.transaction():
            conn.execute("LOCK TABLE riq.cases IN SHARE ROW EXCLUSIVE MODE")  # no case filed meanwhile
            row = conn.execute("SELECT last_value, is_called FROM riq.case_seq").fetchone()
            target = sequence_target(next_case_number(row["last_value"], row["is_called"]))
            if target is not None:
                conn.execute("SELECT setval('riq.case_seq', %s, true)", (target,))

    def fingerprint(self) -> str | None:
        row = self._query(FINGERPRINT_SQL, {"id": CASE_ID})
        return row["fp"] if row else None


# ---------- gateway API ----------


class Api(Protocol):
    def file(self, demo: DemoCase) -> str: ...
    def case(self, case_id: str) -> dict[str, Any]: ...
    def approve(self, case_id: str) -> int: ...


class GatewayApi:
    def __init__(self, base_url: str, bank_key: str, token: str, timeout_s: float = 30) -> None:
        self.http = httpx.Client(base_url=base_url, timeout=timeout_s)
        self.bank_key, self.token = bank_key, token

    def file(self, demo: DemoCase) -> str:
        r = self.http.post("/v1/complaints", headers={"X-API-Key": self.bank_key, "Idempotency-Key": IDEMPOTENCY_KEY},
                           json={"customer_id": demo.customer_id, "txn_ref": demo.txn_ref, "text": demo.text})
        r.raise_for_status()
        return r.json()["case_id"]

    def case(self, case_id: str) -> dict[str, Any]:
        r = self.http.get(f"/v1/cases/{case_id}", headers={"Authorization": f"Bearer {self.token}"})
        r.raise_for_status()
        return r.json()

    def approve(self, case_id: str) -> int:
        return self.http.post(f"/v1/cases/{case_id}/approve",
                              headers={"Authorization": f"Bearer {self.token}"}).status_code


# ---------- the seed ----------


def check_answer_key(row: dict | None, demo: DemoCase = DEMO) -> None:
    """The mock bank must be seeded with the data the demo case documents."""
    if row is None:
        raise SeedError(f"{demo.txn_ref} is not in bank_eval.answer_key: run the mock bank's seed.py first")
    got = (row["category"], row["txn_date"], row["delay_days"], row["refund_amount"], row["compensation_amount"])
    want = (demo.mistake_type, demo.txn_date, demo.delay_days, demo.refund, demo.compensation)
    if got != want:
        raise SeedError(f"answer key for {demo.txn_ref} is {got}, the demo case expects {want}")


def wait_settled(api: Api, case_id: str, timeout_s: float, poll_s: float = 2.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while True:
        case = api.case(case_id)
        if case["status"] in SETTLED:
            return case
        if time.monotonic() > deadline:
            raise SeedError(f"{case_id} still {case['status']!r} after {timeout_s:.0f} s: is the pipeline-worker up?")
        time.sleep(poll_s)


def create(api: Api, db: Database, analyst: str, timeout_s: float = 300) -> dict[str, Any]:
    """File, check and approve the demo case. Never approves a case that differs from the answer key."""
    check_answer_key(db.answer_key(DEMO.txn_ref))
    if os.environ.get("VERIFY_AS_OF_DATE", "").strip() != AS_OF_DATE:
        raise SeedError(f"set VERIFY_AS_OF_DATE={AS_OF_DATE} in .env and recreate gateway-api and "
                        "pipeline-worker, or the delay and compensation won't match the answer key")
    db.point_sequence_at_demo_case()
    case_id = api.file(DEMO)
    if case_id != CASE_ID:
        raise SeedError(f"the complaint became {case_id}, not {CASE_ID} (another case was filed at the same "
                        f"time, or key {IDEMPOTENCY_KEY!r} was used before). Nothing was approved.")
    print(f"filed {case_id}; waiting for the pipeline", flush=True)
    case = wait_settled(api, case_id, timeout_s)
    found = problems_before_approval(case)
    if found:
        raise SeedError(f"{case_id} was not approved, it differs from the expected case:\n  " + "\n  ".join(found))
    status = api.approve(case_id)
    if status != 200:
        raise SeedError(f"approve returned HTTP {status}")
    return api.case(case_id)


def check(api: Api, analyst: str) -> list[str]:
    return problems_after_approval(api.case(CASE_ID), analyst)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only check the existing case")
    parser.add_argument("--gateway", help="gateway base URL (default http://127.0.0.1:$GATEWAY_PORT)")
    parser.add_argument("--timeout", type=float, default=300, help="seconds to wait for the pipeline")
    args = parser.parse_args(argv)

    load_repo_env()
    settings = get_settings()
    analyst = next((a.username for a in settings.accounts if a.role == "analyst"), None)
    if analyst is None:
        print("FAIL  no analyst account in .env (ANALYST_USERNAME / ANALYST_PASSWORD_HASH)")
        return 1
    db = Database(os.environ["DATABASE_URL"])
    base = args.gateway or f"http://127.0.0.1:{os.environ.get('GATEWAY_PORT') or 8000}"
    api = GatewayApi(base, settings.bank_api_key, issue_token(settings, User(analyst, "analyst")))

    try:
        if db.case_exists():
            print(f"{CASE_ID} already exists: checking it (it is never changed)")
            found = check(api, analyst)
        elif args.check:
            print(f"FAIL  {CASE_ID} does not exist (run without --check to create it)")
            return 1
        else:
            create(api, db, analyst, args.timeout)
            found = check(api, analyst)
    except SeedError as exc:
        print(f"FAIL  {exc}")
        return 1
    for problem in found:
        print(f"FAIL  {problem}")
    if not found:
        print(f"PASS  {CASE_ID} approved by {analyst}: refund Rs {DEMO.refund}, compensation Rs "
              f"{DEMO.compensation}, cites {DEMO.clause_id}, full audit trail")
    print(f"fingerprint {db.fingerprint()}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
