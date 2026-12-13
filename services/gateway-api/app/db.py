"""Postgres access as the app role: cases, append-only audit log, idempotency keys."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import numpy as np
import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from riq_pipeline.dedup import CaseRef

APPROVED = {"approved", "edited_and_approved"}
# Customer-facing status (the "My complaints" page and the status endpoint).
PUBLIC_STATUS = {"received": "Registered", "processing": "In progress", "awaiting_approval": "In progress",
                 "needs_human": "In progress", "pending_checker": "In progress", "escalated": "In progress", "approved": "Resolved",
                 "edited_and_approved": "Resolved"}
STATUS_KIND = {"Registered": "status_registered", "In progress": "status_in_progress", "Resolved": "status_resolved"}
STATUS_TEXT = {
    "status_registered": "ResolveIQ: your complaint {case_id} is registered. We will update you here.",
    "status_in_progress": "ResolveIQ: we are working on complaint {case_id}.",
    "status_resolved": "ResolveIQ: complaint {case_id} is resolved. Our reply has been sent to your email.",
}


def status_text(kind: str, case_id: str) -> str:
    return STATUS_TEXT[kind].format(case_id=case_id)


STATUS_ACTIONS = {"awaiting_approval", "needs_human", "approved", "edited_and_approved", "escalated"}
JSON_COLUMNS = {"classification", "dedup", "verified", "retrieval", "draft", "needs_human_reasons",
                "txn_refs", "redaction_counts", "dedup_facts"}
PLAIN_COLUMNS = {"status", "rbi_category", "urgency", "final_reply", "decided_by", "decided_at",
                 "escalation_level", "maker", "maker_action", "proposed_reply", "pending_from"}
NOT_AUDITED = {"embedding", "dedup_facts"}  # vectors and hashes are noise in an audit trail
# Verify's facts give the list its "age vs RBI deadline" columns (computed by code in Verify).
VERIFY_COLUMNS = ("verified->>'mistake_type' AS mistake_type, (verified->>'deadline')::date AS rbi_deadline, "
                  "(verified->>'delay_days')::int AS delay_days, "
                  "verified->>'refund' AS refund, verified->>'compensation' AS compensation, "
                  "draft->'facts'->>'total' AS draft_total")
LIST_COLUMNS = ("case_id, customer_id, txn_ref, status, rbi_category, urgency, needs_human_reasons, "
                f"created_at, updated_at, decided_at, escalation_level, maker, {VERIFY_COLUMNS}")


def make_pool(url: str, **kwargs) -> ConnectionPool:
    def configure(conn: psycopg.Connection) -> None:
        register_vector(conn)

    return ConnectionPool(url, min_size=1, max_size=6, open=False, configure=configure,
                          kwargs={"row_factory": dict_row, **kwargs})


def make_checkpointer_pool(url: str) -> ConnectionPool:
    """LangGraph's PostgresSaver needs autocommit, dict rows, no prepared statements, and our schema."""
    return ConnectionPool(url, min_size=1, max_size=4, open=False,
                          kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
                                  "options": "-c search_path=riq_graph"})


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


class CaseRepo:
    def __init__(self, pool: ConnectionPool) -> None:
        self.pool = pool

    # ---------- intake ----------

    def find_idempotent(self, client: str, key: str) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute("SELECT body_sha256, case_id FROM riq.idempotency_keys "
                                "WHERE client = %s AND key = %s", (client, key)).fetchone()

    def create_case(self, client: str, key: str, body_sha256: str, customer_id: int, txn_ref: str | None,
                    redacted_text: str, redaction_counts: dict,
                    dedup_facts: dict | None = None) -> tuple[str, bool]:
        """Create a case and its idempotency key in one transaction. Returns (case_id, created).

        dedup_facts is stored here, at intake, so a re-filing that arrives seconds later
        already sees this case's facts (storing them in the pipeline's dedup step raced)."""
        with self.pool.connection() as conn:
            try:
                with conn.transaction():
                    n = conn.execute("SELECT nextval('riq.case_seq') AS n").fetchone()["n"]
                    case_id = f"RIQ-{n}"
                    conn.execute(
                        "INSERT INTO riq.cases (case_id, customer_id, txn_ref, source_client, status, "
                        "redacted_text, redaction_counts, txn_refs, dedup_facts) "
                        "VALUES (%s,%s,%s,%s,'received',%s,%s,%s,%s)",
                        (case_id, customer_id, txn_ref, client, redacted_text, Jsonb(redaction_counts),
                         Jsonb([txn_ref] if txn_ref else []), None if dedup_facts is None else Jsonb(dedup_facts)))
                    conn.execute("INSERT INTO riq.idempotency_keys (client, key, body_sha256, case_id) "
                                 "VALUES (%s,%s,%s,%s)", (client, key, body_sha256, case_id))
                    self._audit(conn, case_id, f"bank:{client}", "received", None,
                                {"customer_id": customer_id, "txn_ref": txn_ref,
                                 "redaction_counts": redaction_counts})
                    self._audit(conn, case_id, "system", "redacted", None, {"redaction_counts": redaction_counts})
                    self._status_message(conn, case_id, "received")
                return case_id, True
            except psycopg.errors.UniqueViolation:  # same key raced in from another request
                row = self.find_idempotent(client, key)
                assert row is not None
                return row["case_id"], False

    def demo_usage_today(self) -> int:
        """LLM-using requests since midnight IST, for DEMO_MODE's daily cap. Counted from the
        database, so a restart does not reset it; seeded demo cases don't count."""
        today = "date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata'"
        with self.pool.connection() as conn:
            return conn.execute(
                f"SELECT (SELECT count(*) FROM riq.cases WHERE source_client <> 'demo-seed' AND created_at >= {today}) "
                f"+ (SELECT count(*) FROM riq.audit_log WHERE action = 'assistant_asked' AND at >= {today}) AS n"
            ).fetchone()["n"]

    # ---------- pipeline events ----------

    def record(self, case_id: str, action: str, changes: dict[str, Any], actor: str = "system") -> None:
        """Apply column changes and write one audit row with before/after of what changed."""
        decision = changes.pop("decision", None)
        if decision:
            changes |= {"decided_by": decision.get("by"), "decided_at": datetime.now().astimezone()}
            actor = decision.get("by") or actor
            if decision.get("body") is not None:
                changes["final_reply"] = decision["body"]
        columns = [c for c in changes if c in JSON_COLUMNS | PLAIN_COLUMNS | {"embedding"}]
        with self.pool.connection() as conn, conn.transaction():
            before = conn.execute(f"SELECT status, {', '.join(columns) if columns else 'status'} "
                                  "FROM riq.cases WHERE case_id = %s FOR UPDATE", (case_id,)).fetchone()
            if before is None:
                raise KeyError(case_id)
            if action in STATUS_ACTIONS and before["status"] == changes.get("status") and not decision:
                return  # already recorded (e.g. a replayed step)
            if columns:
                sets = ", ".join(f"{c} = %s" for c in columns)
                values = [self._db_value(c, changes[c]) for c in columns]
                conn.execute(f"UPDATE riq.cases SET {sets}, updated_at = now() WHERE case_id = %s",
                             (*values, case_id))
            audited = [c for c in columns if c not in NOT_AUDITED]
            after = {c: changes[c] for c in audited}
            if decision:
                after["decision"] = {k: v for k, v in decision.items() if k != "body"} | (
                    {"body_chars": len(decision["body"])} if decision.get("body") else {})
            self._audit(conn, case_id, actor, action, {c: before.get(c) for c in audited} or None, after)
            if changes.get("status") in APPROVED:  # same transaction as the approval: never lost
                conn.execute("INSERT INTO riq.outbox (case_id, kind, channel) VALUES (%s, 'customer_reply', 'email'), "
                             "(%s, 'bank_webhook', 'webhook') ON CONFLICT (case_id, kind, channel) DO NOTHING",
                             (case_id, case_id))
            if changes.get("status"):
                self._status_message(conn, case_id, changes["status"])

    def transition(self, case_id: str, action: str, actor: str, expect: dict[str, Any],
                   changes: dict[str, Any], note: str | None = None) -> bool:
        """A person's step that does not finish the case (propose, return, escalate).

        Applied only if the row still holds the `expect` values, so two clicks cannot
        both win. Returns False when someone else got there first."""
        columns = [c for c in changes if c in PLAIN_COLUMNS]
        with self.pool.connection() as conn, conn.transaction():
            before = conn.execute("SELECT * FROM riq.cases WHERE case_id = %s FOR UPDATE", (case_id,)).fetchone()
            if before is None or any(before[k] != v for k, v in expect.items()):
                return False
            sets = ", ".join(f"{c} = %s" for c in columns)
            conn.execute(f"UPDATE riq.cases SET {sets}, updated_at = now() WHERE case_id = %s",
                         (*[changes[c] for c in columns], case_id))
            after = {c: changes[c] for c in columns if c != "proposed_reply"}
            after["decision"] = {"action": action, "by": actor, "note": note}
            self._audit(conn, case_id, actor, action, {c: before[c] for c in after if c in columns}, after)
            if changes.get("status"):
                self._status_message(conn, case_id, changes["status"])
        return True

    def note(self, case_id: str, actor: str, action: str, detail: dict) -> None:
        """An audit row with no change to the case."""
        with self.pool.connection() as conn:
            self._audit(conn, case_id, actor, action, None, detail)

    @staticmethod
    def _status_message(conn: psycopg.Connection, case_id: str, status: str) -> None:
        """One simulated-SMS status message per public status (Registered / In progress /
        Resolved), written in the same transaction as the change; the unique key makes it once."""
        kind = STATUS_KIND.get(PUBLIC_STATUS.get(status, ""))
        if kind:
            conn.execute("INSERT INTO riq.outbox (case_id, kind, channel) VALUES (%s, %s, 'inbox') "
                         "ON CONFLICT (case_id, kind, channel) DO NOTHING", (case_id, kind))

    @staticmethod
    def _db_value(column: str, value: Any) -> Any:
        if column in JSON_COLUMNS:
            return Jsonb(_jsonable(value))
        if column == "embedding":
            return None if value is None else np.asarray(value, dtype=np.float32)
        return value

    @staticmethod
    def _audit(conn: psycopg.Connection, case_id: str, actor: str, action: str, before, after) -> None:
        conn.execute("INSERT INTO riq.audit_log (case_id, actor, action, before, after) VALUES (%s,%s,%s,%s,%s)",
                     (case_id, actor, action, None if before is None else Jsonb(_jsonable(before)),
                      None if after is None else Jsonb(_jsonable(after))))

    # ---------- outbox ----------

    def outbox_rows(self, case_id: str, kind: str | None = None) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute("SELECT id, case_id, kind, channel, status, attempts, last_error, sent_at "
                                "FROM riq.outbox WHERE case_id = %s AND (%s::text IS NULL OR kind = %s) ORDER BY id",
                                (case_id, kind, kind)).fetchall()

    def status_views(self, customer_id: int | None = None, case_id: str | None = None,
                     limit: int = 50) -> list[dict]:
        """Customer-safe view: public status and the status messages already delivered.
        No complaint text, amounts or reply body."""
        with self.pool.connection() as conn:
            cases = conn.execute(
                "SELECT case_id, status, created_at, updated_at FROM riq.cases "
                "WHERE (%s::bigint IS NULL OR customer_id = %s) AND (%s::text IS NULL OR case_id = %s) "
                "ORDER BY created_at DESC LIMIT %s", (customer_id, customer_id, case_id, case_id, limit)).fetchall()
            ids = [c["case_id"] for c in cases]
            msgs = conn.execute("SELECT case_id, kind, sent_at FROM riq.outbox WHERE case_id = ANY(%s) "
                                "AND channel = 'inbox' AND status = 'logged' ORDER BY id", (ids,)).fetchall()
        by_case: dict[str, list[dict]] = {}
        for m in msgs:
            by_case.setdefault(m["case_id"], []).append(
                {"status": next(k for k, v in STATUS_KIND.items() if v == m["kind"]),
                 "text": status_text(m["kind"], m["case_id"]), "at": m["sent_at"]})
        return [{"case_id": c["case_id"], "status": PUBLIC_STATUS.get(c["status"], "In progress"),
                 "filed_at": c["created_at"], "updated_at": c["updated_at"],
                 "messages": by_case.get(c["case_id"], [])} for c in cases]

    # ---------- reads ----------

    def get(self, case_id: str) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute(f"SELECT *, {VERIFY_COLUMNS} FROM riq.cases WHERE case_id = %s",
                               (case_id,)).fetchone()
            if row is None:
                return None
            row.pop("embedding", None)
            row["audit"] = conn.execute("SELECT actor, action, before, after, at FROM riq.audit_log "
                                        "WHERE case_id = %s ORDER BY id", (case_id,)).fetchall()
            return row

    def list(self, status: str | None, limit: int) -> list[dict]:
        with self.pool.connection() as conn:
            if status:
                return conn.execute(f"SELECT {LIST_COLUMNS} FROM riq.cases WHERE status = %s "
                                    "ORDER BY created_at DESC LIMIT %s", (status, limit)).fetchall()
            return conn.execute(f"SELECT {LIST_COLUMNS} FROM riq.cases ORDER BY created_at DESC LIMIT %s",
                                (limit,)).fetchall()

    def unstarted(self) -> list[str]:
        """Cases filed but not yet picked up by the pipeline, oldest first."""
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT case_id FROM riq.cases WHERE status = 'received' ORDER BY created_at").fetchall()
        return [r["case_id"] for r in rows]

    def earlier_cases(self, customer_id: int, exclude_case_id: str) -> list[CaseRef]:
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT case_id, customer_id, txn_refs, created_at, embedding, dedup_facts FROM riq.cases "
                                "WHERE customer_id = %s AND case_id <> %s "
                                # only cases filed before this one: with a queue, a later re-filing can
                                # exist before this case runs, and must not make the original the "duplicate"
                                "AND created_at < (SELECT created_at FROM riq.cases WHERE case_id = %s) "
                                "ORDER BY created_at DESC LIMIT 200",
                                (customer_id, exclude_case_id, exclude_case_id)).fetchall()
        return [CaseRef(case_id=r["case_id"], customer_id=r["customer_id"], txn_refs=r["txn_refs"] or [],
                        created_at=r["created_at"],
                        embedding=None if r["embedding"] is None else list(r["embedding"].to_list()),
                        facts=r["dedup_facts"])
                for r in rows]
