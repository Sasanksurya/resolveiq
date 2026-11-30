"""Alertmanager -> email. The notification-service serves this at POST /alerts.

Alertmanager (deploy/monitoring/alertmanager.yml) posts its webhook JSON here with
`Authorization: Bearer <ALERT_WEBHOOK_TOKEN>`. One email per notification goes to ALERT_EMAIL
through riq_notify, so NOTIFY_MODE=test still applies: only ALLOWED_EMAILS can receive it.
Using riq_notify instead of Alertmanager's own SMTP keeps that allowlist in one place.

The email names the alert, its severity, summary and the runbook link; no complaint text
(alert labels never contain any).
"""

from __future__ import annotations

import hmac
import json
import logging
import os

from riq_pipeline.metrics import counter

from app.notify import Alerter

log = logging.getLogger(__name__)
WEBHOOKS = counter("riq_alert_webhooks_total", "Alertmanager notifications received, by result", ["result"])
MAX_ALERTS_IN_EMAIL = 20


def expected_token(env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return (env.get("ALERT_WEBHOOK_TOKEN") or "").strip()


def authorized(headers: dict[str, str], token: str) -> bool:
    if not token:
        return False  # no token configured: refuse rather than accept anyone
    given = headers.get("authorization", "")
    return hmac.compare_digest(given.encode(), f"Bearer {token}".encode())


def render(payload: dict) -> tuple[str, str]:
    """(subject, body) for one Alertmanager notification."""
    alerts = payload.get("alerts") or []
    firing = [a for a in alerts if a.get("status") == "firing"]
    status = "FIRING" if firing else "RESOLVED"
    name = (payload.get("commonLabels") or {}).get("alertname") or (payload.get("groupLabels") or {}).get(
        "alertname") or "alert"
    subject = f"[ResolveIQ] {status}: {name} ({len(firing) or len(alerts)})"
    lines = [f"Alertmanager reports {len(firing)} firing, {len(alerts) - len(firing)} resolved.", ""]
    for a in alerts[:MAX_ALERTS_IN_EMAIL]:
        labels, notes = a.get("labels") or {}, a.get("annotations") or {}
        lines += [f"- {labels.get('alertname', '?')} [{labels.get('severity', '?')}] {a.get('status', '?')} "
                  f"since {a.get('startsAt', '?')}",
                  f"  {notes.get('summary', '')}".rstrip()]
        if notes.get("description"):
            lines.append(f"  {notes['description']}")
        if notes.get("runbook"):
            lines.append(f"  Runbook: {notes['runbook']}")
    if len(alerts) > MAX_ALERTS_IN_EMAIL:
        lines.append(f"... and {len(alerts) - MAX_ALERTS_IN_EMAIL} more")
    if payload.get("externalURL"):
        lines += ["", f"Alertmanager: {payload['externalURL']}"]
    return subject[:200], "\n".join(lines)[:4000]


def make_route(alerter: Alerter, token: str | None = None):
    """A metrics.serve() POST route: (body, headers) -> (status, json)."""
    secret = expected_token() if token is None else token

    def route(body: bytes, headers: dict[str, str]) -> tuple[int, dict]:
        if not authorized(headers, secret):
            WEBHOOKS.inc(result="unauthorized")
            return 401, {"detail": "unauthorized"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            WEBHOOKS.inc(result="bad_request")
            return 400, {"detail": "body is not JSON"}
        subject, text = render(payload)
        delivery = alerter.send("ops", subject, text)
        WEBHOOKS.inc(result=delivery)
        log.warning(json.dumps({"event": "alert_email", "subject": subject, "delivery": delivery}))
        return 200, {"delivery": delivery}

    return route
