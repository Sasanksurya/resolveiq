"""Metrics and correlation ids for the gateway (and the ops gauges Prometheus alerts on).

* `instrument(app, service)`: one middleware that times every request (by route template, so
  /v1/cases/RIQ-1 and /v1/cases/RIQ-2 are one series), counts errors, and sets the correlation id
  (X-Correlation-ID header, else the case id in the path) for every log line of the request.
  Adds GET /metrics.
* `register_ops_gauges(repo, queue)`: queue depth, dead-letter sizes and RBI deadline breaches,
  read at scrape time (one SQL query + one Redis round trip, cached 15 s).

RBI deadline: under the RBI Integrated Ombudsman Scheme 2026 the customer may complain to the
Ombudsman when the bank has not replied within 30 days. A case still open (not approved /
edited_and_approved) RBI_RESOLUTION_DAYS after it was received is breaching; from
RBI_AT_RISK_DAYS it is "at risk", so there is time to act.
"""

from __future__ import annotations

import os
import re
import time

from fastapi import FastAPI, Request, Response
from riq_pipeline.logjson import reset_correlation_id, set_correlation_id
from riq_pipeline.metrics import CONTENT_TYPE, REGISTRY, Cached, counter, gauge, histogram

CASE_ID = re.compile(r"\bRIQ-\d{1,12}\b")
HEADER = "X-Correlation-ID"
SAFE_HEADER = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")  # never echo arbitrary text into logs/headers
CLOSED = ("approved", "edited_and_approved")

REQUESTS = counter("riq_http_requests_total", "HTTP requests by route and status code",
                   ["service", "method", "route", "status"])
LATENCY = histogram("riq_http_request_duration_seconds", "HTTP request latency", ["service", "method", "route"])
COMPLAINTS = counter("riq_complaints_received_total", "Complaints accepted (new cases, not replays)")


def rbi_days() -> tuple[int, int]:
    return (int(os.environ.get("RBI_RESOLUTION_DAYS") or 30), int(os.environ.get("RBI_AT_RISK_DAYS") or 25))


def correlation_from(request: Request) -> str | None:
    given = request.headers.get(HEADER, "")
    if given and SAFE_HEADER.match(given):
        return given
    found = CASE_ID.search(request.url.path)
    return found.group(0) if found else None


def instrument(app: FastAPI, service: str, expose_metrics: bool = True) -> None:
    @app.middleware("http")
    async def observe(request: Request, call_next):
        cid = correlation_from(request)
        token = set_correlation_id(cid)
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            if cid and HEADER not in response.headers:
                response.headers[HEADER] = cid
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            LATENCY.observe(time.perf_counter() - started, service=service, method=request.method, route=route)
            REQUESTS.inc(service=service, method=request.method, route=route, status=str(status))
            reset_correlation_id(token)

    if not expose_metrics:  # a public host: nothing scrapes it, so don't publish counts
        return

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(REGISTRY.render(), media_type=CONTENT_TYPE)


OPS_SQL = """
SELECT
  count(*) FILTER (WHERE status NOT IN ('approved', 'edited_and_approved'))                    AS open,
  count(*) FILTER (WHERE status NOT IN ('approved', 'edited_and_approved')
                   AND created_at <  now() - make_interval(days => %(due)s))                    AS breached,
  count(*) FILTER (WHERE status NOT IN ('approved', 'edited_and_approved')
                   AND created_at <  now() - make_interval(days => %(risk)s)
                   AND created_at >= now() - make_interval(days => %(due)s))                    AS at_risk,
  coalesce(max(extract(epoch FROM now() - created_at) / 86400)
           FILTER (WHERE status NOT IN ('approved', 'edited_and_approved')), 0)                 AS oldest_days,
  (SELECT count(*) FROM riq.outbox WHERE status = 'dead')                                       AS outbox_dead,
  (SELECT count(*) FROM riq.outbox WHERE status = 'pending')                                    AS outbox_pending
FROM riq.cases
"""
STATUS_SQL = "SELECT status, count(*) AS n FROM riq.cases GROUP BY status"


def read_ops(repo, queue) -> dict:
    due, risk = rbi_days()
    with repo.pool.connection() as conn:
        row = conn.execute(OPS_SQL, {"due": due, "risk": risk}).fetchone()
        by_status = {r["status"]: r["n"] for r in conn.execute(STATUS_SQL).fetchall()}
    stats = queue.stats() if queue is not None else {}
    return {"db": row, "by_status": by_status, "queue": stats}


def register_ops_gauges(repo, queue, ttl_s: float = 15.0) -> Cached:
    ops = Cached(lambda: read_ops(repo, queue), ttl_s)

    gauge("riq_cases", "Cases by status", ["status"]).set_callback(
        lambda: {(s,): n for s, n in ops()["by_status"].items()})
    gauge("riq_cases_open", "Cases not yet resolved").set_callback(lambda: ops()["db"]["open"])
    gauge("riq_rbi_deadline_breaches", "Open cases older than RBI_RESOLUTION_DAYS (30)").set_callback(
        lambda: ops()["db"]["breached"])
    gauge("riq_rbi_deadline_at_risk", "Open cases between RBI_AT_RISK_DAYS and RBI_RESOLUTION_DAYS old").set_callback(
        lambda: ops()["db"]["at_risk"])
    gauge("riq_oldest_open_case_age_days", "Age of the oldest open case").set_callback(
        lambda: float(ops()["db"]["oldest_days"]))
    gauge("riq_outbox_pending", "Outbox rows waiting to be sent").set_callback(lambda: ops()["db"]["outbox_pending"])
    gauge("riq_queue_jobs", "Pipeline queue jobs by state (ready, processing, delayed, dead)", ["state"]).set_callback(
        lambda: {(s,): n for s, n in ops()["queue"].items()})
    gauge("riq_dead_letter_size", "Dead-lettered items: pipeline jobs (Redis) and outbox rows (DB)",
          ["queue"]).set_callback(lambda: {("pipeline",): ops()["queue"].get("dead", 0),
                                           ("outbox",): ops()["db"]["outbox_dead"]})
    return ops
