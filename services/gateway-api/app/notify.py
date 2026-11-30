"""Customer replies (from the outbox) and operator alerts (dead-lettered jobs), via riq_notify.

* OutboxSender: sends each pending outbox row once. The row was written in the same
  transaction as the approval, so a crash between approving and sending never loses the
  message. The address is looked up from the bank at send time and never stored. Transient
  failures retry with growing waits; after OUTBOX_MAX_ATTEMPTS the row is dead and the
  operator gets an alert.
* Alerts: an email to ALERT_EMAIL (default: the first ALLOWED_EMAILS entry) when a pipeline
  job or an outbox row is dead-lettered. Alerts carry the case id and the error type, never
  complaint text or customer details.

With NOTIFY_MODE=test only allowlisted addresses (ALLOWED_EMAILS) receive anything; every
other customer email is recorded as "blocked".
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from typing import Literal

from riq_notify.models import Notification, mask
from riq_notify.notifier import Notifier
from riq_pipeline.logjson import correlation
from riq_pipeline.metrics import counter

from app.db import CaseRepo, status_text
from app.webhook import WebhookPoster, poster_from_env

log = logging.getLogger(__name__)
OUTBOX = counter("riq_outbox_deliveries_total", "Outbox rows handled, by kind and result "
                 "(sent, logged, blocked, retry, dead)", ["kind", "status"])
ALERTS = counter("riq_alert_emails_total", "Operator alert emails, by delivery status", ["status"])

DEFAULT_OUTBOX_MAX_ATTEMPTS = 5
TERMINAL = {"sent", "logged", "blocked"}
FOOTER = ("\n\n-- \nCase {case_id}. ResolveIQ (simulated bank, test data only). "
          "Please quote the case id if you reply.")


def shadow_mode(env: dict[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return (env.get("SHADOW_MODE") or "0").strip().lower() in {"1", "true", "yes"}


def alert_address(env: dict[str, str] | None = None) -> str | None:
    env = os.environ if env is None else env
    explicit = (env.get("ALERT_EMAIL") or "").strip()
    if explicit:
        return explicit
    allowed = [a.strip() for a in (env.get("ALLOWED_EMAILS") or "").split(",") if a.strip()]
    return allowed[0] if allowed else (env.get("SMTP_USER") or "").strip() or None


class Alerter:
    def __init__(self, notifier: Notifier, to: str | None) -> None:
        self.notifier, self.to = notifier, to

    def send(self, case_id: str, subject: str, body: str) -> str:
        if not self.to:
            log.error(json.dumps({"event": "alert_not_sent", "reason": "no ALERT_EMAIL / ALLOWED_EMAILS",
                                  "case_id": case_id, "subject": subject}))
            ALERTS.inc(status="unconfigured")
            return "unconfigured"
        delivery = self.notifier.send(Notification(case_id=case_id[:40] or "ops", channel="email", to=self.to,
                                                   subject=subject[:200], body=body[:4000]))
        ALERTS.inc(status=delivery.status)
        return delivery.status


def short_error(error: str) -> str:
    """Error type and the first line, capped: enough to act on, too short to leak a payload."""
    return (error or "unknown error").splitlines()[0][:300]


def dead_job_handler(pipeline, alerter: Alerter, max_attempts: int) -> Callable[[str, dict, str], None]:
    """JobQueue on_dead hook: the case goes to a human, and the operator gets an email."""

    def on_dead(job_id: str, payload: dict, error: str) -> None:
        case_id = str(payload.get("case_id") or "unknown")
        if case_id != "unknown":
            try:
                pipeline.fail_case(case_id, f"pipeline failed {max_attempts} times; job dead-lettered")
            except Exception:  # noqa: BLE001 - the alert must still go out
                log.exception("could not mark %s needs_human", case_id)
        status = alerter.send(case_id, f"[ResolveIQ] job dead-lettered: {case_id}",
                              f"A pipeline job failed {max_attempts} times and is now on the dead-letter list.\n\n"
                              f"Case: {case_id}\nJob: {job_id}\nLast error: {short_error(error)}\n\n"
                              "The case is marked needs_human. After fixing the cause, requeue it with:\n"
                              f"  uv run python -m app.worker requeue {job_id}")
        log.error(json.dumps({"event": "dead_job_alert", "case_id": case_id, "job": job_id, "alert": status}))

    return on_dead


class OutboxSender:
    def __init__(self, repo: CaseRepo, notifier: Notifier, contact_of: Callable[[int], str | None],
                 alerter: Alerter | None = None, max_attempts: int | None = None,
                 base_delay_s: float = 5.0, max_delay_s: float = 300.0,
                 webhook: WebhookPoster | None | Literal["env"] = "env", shadow: bool | None = None) -> None:
        self.repo, self.notifier, self.contact_of, self.alerter = repo, notifier, contact_of, alerter
        # SHADOW_MODE=1: everything runs, nothing reaches the customer or the bank; replies are logged.
        self.shadow = shadow_mode() if shadow is None else shadow
        self.webhook = poster_from_env() if webhook == "env" else webhook
        self.max_attempts = max_attempts or int(os.environ.get("OUTBOX_MAX_ATTEMPTS") or DEFAULT_OUTBOX_MAX_ATTEMPTS)
        self.base_delay_s, self.max_delay_s = base_delay_s, max_delay_s

    def run_once(self, limit: int = 10) -> list[dict]:
        """Send up to `limit` due rows. Each row is locked while it is sent (SKIP LOCKED), so two
        senders never send the same row. Returns what happened to each row."""
        results, seen = [], [0]  # each row at most once per pass
        for _ in range(limit):
            with self.repo.pool.connection() as conn, conn.transaction():
                row = conn.execute(
                    "SELECT o.id, o.case_id, o.kind, o.channel, o.attempts, c.customer_id, c.final_reply, c.status AS case_status, "
                    "c.decided_by, c.decided_at "
                    "FROM riq.outbox o JOIN riq.cases c USING (case_id) "
                    "WHERE o.status = 'pending' AND o.next_attempt_at <= now() AND o.id <> ALL(%s) "
                    "ORDER BY o.id LIMIT 1 FOR UPDATE OF o SKIP LOCKED", (seen,)).fetchone()
                if row is None:
                    break
                seen.append(row["id"])
                with correlation(row["case_id"]):
                    status, detail = self._deliver(row)
                if status in TERMINAL:
                    conn.execute("UPDATE riq.outbox SET status = %s, attempts = attempts + 1, last_error = %s, "
                                 "sent_at = now() WHERE id = %s",
                                 (status, None if status == "sent" else detail[:500], row["id"]))
                else:
                    attempts = row["attempts"] + 1
                    if attempts >= self.max_attempts:
                        status = "dead"
                        conn.execute("UPDATE riq.outbox SET status = 'dead', attempts = %s, last_error = %s "
                                     "WHERE id = %s", (attempts, detail[:500], row["id"]))
                    else:
                        wait = min(self.max_delay_s, self.base_delay_s * 2 ** (attempts - 1))
                        status = "retry"
                        conn.execute("UPDATE riq.outbox SET attempts = %s, last_error = %s, "
                                     "next_attempt_at = now() + make_interval(secs => %s) WHERE id = %s",
                                     (attempts, detail[:500], wait, row["id"]))
            result = {"id": row["id"], "case_id": row["case_id"], "kind": row["kind"], "status": status,
                      "detail": detail}
            log.info(json.dumps({"event": "outbox", **result}))
            OUTBOX.inc(kind=row["kind"], status=status)
            if status == "dead" and self.alerter:
                self.alerter.send(row["case_id"], f"[ResolveIQ] {row['kind']} not delivered: {row['case_id']}",
                                  f"The {row['kind']} for case {row['case_id']} failed {self.max_attempts} "
                                  f"times and is dead-lettered in riq.outbox (id {row['id']}).\n\n"
                                  f"Last error: {short_error(detail)}")
            results.append(result)
        return results

    def _deliver(self, row: dict) -> tuple[str, str]:
        """('sent' | 'logged' | 'blocked', detail) when finished, ('failed', error) to retry."""
        if row["channel"] == "inbox":  # simulated SMS: shown on the "My complaints" page
            text = status_text(row["kind"], row["case_id"])
            log.info(json.dumps({"event": "status_message", "case_id": row["case_id"], "kind": row["kind"]}))
            return "logged", text
        if self.shadow and row["kind"] in {"customer_reply", "bank_webhook"}:
            log.info(json.dumps({"event": "shadow_not_sent", "case_id": row["case_id"], "kind": row["kind"],
                                 "reply": row["final_reply"]}))
            return "logged", "shadow mode: not sent"
        if row["kind"] == "bank_webhook":
            return self._webhook(row)
        if not row["final_reply"]:
            return "blocked", "case has no final reply"
        try:
            to = self.contact_of(row["customer_id"])
        except Exception as exc:  # noqa: BLE001 - e.g. bank down: retry later
            return "failed", f"contact lookup: {type(exc).__name__}: {exc}"
        if not to:
            return "blocked", "no email address on file"
        delivery = self.notifier.send(Notification(
            case_id=row["case_id"], channel="email", to=to,
            subject=f"Update on your complaint {row['case_id']}",
            body=(row["final_reply"] + FOOTER.format(case_id=row["case_id"]))[:4000]))
        detail = delivery.detail or f"{delivery.sender} -> {mask(to)}"
        return ("failed" if delivery.status == "failed" else delivery.status), detail

    def _webhook(self, row: dict) -> tuple[str, str]:
        """Tell the bank's complaint system the case is resolved (signed; retried like any row)."""
        if self.webhook is None:
            return "logged", "no BANK_WEBHOOK_URL configured"
        decided_at = row["decided_at"].isoformat() if row["decided_at"] else None
        return self.webhook({"event": "complaint.resolved", "case_id": row["case_id"],
                             "customer_id": row["customer_id"], "status": row["case_status"],
                             "decided_by": row["decided_by"], "decided_at": decided_at,
                             "reply": row["final_reply"]})
