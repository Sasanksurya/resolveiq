"""Writes dashboards/resolveiq.json (the provisioned Grafana dashboard) from the panel list below.

    python3 deploy/monitoring/grafana/build_dashboard.py

Edit the panels here, not the JSON: 14 panels are easier to review as Python than as 1,000
lines of Grafana JSON. Standard library only.
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).parent / "dashboards" / "resolveiq.json"
DS = {"type": "prometheus", "uid": "prometheus"}

# (title, kind, [(expr, legend)], unit, width, description)
ROWS: list[tuple[str, list[tuple]]] = [
    ("Service health", [
        ("Services up", "stat", [("up{job=\"resolveiq\"}", "{{service}}")], "none", 8,
         "1 = Prometheus can scrape the service's /metrics."),
        ("Requests / s by service", "timeseries",
         [("sum by (service) (rate(riq_http_requests_total[5m]))", "{{service}}")], "reqps", 8, ""),
        ("5xx error rate", "timeseries",
         [("sum by (service) (rate(riq_http_requests_total{status=~\"5..\"}[5m])) / "
           "sum by (service) (rate(riq_http_requests_total[5m]))", "{{service}}")], "percentunit", 8,
         "Alert at 5% for 5 minutes."),
        ("p95 latency by route", "timeseries",
         [("histogram_quantile(0.95, sum by (le, service, route) (rate(riq_http_request_duration_seconds_bucket[5m])))",
           "{{service}} {{route}}")], "s", 24, ""),
    ]),
    ("Pipeline", [
        ("Queue depth", "timeseries", [("riq_queue_jobs", "{{state}}")], "none", 8,
         "Jobs waiting (ready, delayed), running (processing) and dead."),
        ("Dead-letter size", "stat", [("riq_dead_letter_size", "{{queue}}")], "none", 8,
         "Anything above 0 fires DeadLetterNotEmpty. Runbook: docs/runbooks/dead-letter.md"),
        ("Jobs by outcome / min", "timeseries",
         [("sum by (outcome) (rate(riq_jobs_total[5m])) * 60", "{{outcome}}")], "none", 8, ""),
        ("Outbox deliveries / min", "timeseries",
         [("sum by (kind, status) (rate(riq_outbox_deliveries_total[5m])) * 60", "{{kind}} {{status}}")],
         "none", 12, ""),
        ("Circuit breakers", "stat", [("riq_circuit_breaker_state", "{{breaker}}")], "none", 12,
         "0 closed, 1 half-open, 2 open."),
    ]),
    ("LLM", [
        ("LLM p95 latency by model", "timeseries",
         [("histogram_quantile(0.95, sum by (le, model) (rate(riq_llm_call_duration_seconds_bucket[5m])))",
           "{{model}}")], "s", 8, ""),
        ("LLM tokens / min", "timeseries",
         [("sum by (model, direction) (rate(riq_llm_tokens_total[5m])) * 60", "{{model}} {{direction}}")],
         "none", 8, ""),
        ("LLM fallbacks (1 h)", "stat",
         [("sum(increase(riq_llm_fallbacks_total[1h]))", "fallbacks"),
          ("sum(increase(riq_llm_all_failed_total[1h]))", "all models failed")], "none", 8,
         "Runbook: docs/runbooks/groq-outage.md"),
    ]),
    ("RBI deadlines", [
        ("Open cases by status", "timeseries", [("riq_cases{status!~\"approved|edited_and_approved\"}", "{{status}}")],
         "none", 12, ""),
        ("Deadline breaches / at risk", "stat",
         [("riq_rbi_deadline_breaches", "breached (> 30 days)"), ("riq_rbi_deadline_at_risk", "at risk (25-30 days)")],
         "none", 6, "RB-IOS 2021: the customer may go to the Ombudsman after 30 days without a reply."),
        ("Oldest open case", "stat", [("riq_oldest_open_case_age_days", "days")], "d", 6, ""),
    ]),
]


STAT_STEPS = {
    "Services up": [("red", None), ("green", 1)],
    "Circuit breakers": [("green", None), ("orange", 1), ("red", 2)],
    "Oldest open case": [("green", None), ("orange", 25), ("red", 30)],
}


def panel(pid: int, title: str, kind: str, targets: list[tuple], unit: str, width: int, desc: str,
          x: int, y: int) -> dict:
    p = {"id": pid, "type": kind, "title": title, "description": desc, "datasource": DS,
         "gridPos": {"x": x, "y": y, "w": width, "h": 7},
         "targets": [{"refId": chr(65 + i), "datasource": DS, "expr": e, "legendFormat": legend}
                     for i, (e, legend) in enumerate(targets)],
         "fieldConfig": {"defaults": {"unit": unit}, "overrides": []}, "options": {}}
    if kind == "stat":
        steps = STAT_STEPS.get(title, [("green", None), ("red", 1)])  # default: anything above 0 is bad
        p["fieldConfig"]["defaults"]["thresholds"] = {
            "mode": "absolute", "steps": [{"color": c, "value": v} for c, v in steps]}
        p["fieldConfig"]["defaults"]["color"] = {"mode": "thresholds"}
        p["options"] = {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background", "textMode": "auto"}
    return p


def build() -> dict:
    panels, pid, y = [], 1, 0
    for row_title, items in ROWS:
        panels.append({"id": pid, "type": "row", "title": row_title, "collapsed": False,
                       "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})
        pid, y, x = pid + 1, y + 1, 0
        for title, kind, targets, unit, width, desc in items:
            if x + width > 24:
                x, y = 0, y + 7
            panels.append(panel(pid, title, kind, targets, unit, width, desc, x, y))
            pid, x = pid + 1, x + width
        y += 7
    return {"uid": "resolveiq", "title": "ResolveIQ", "tags": ["resolveiq"], "timezone": "browser",
            "schemaVersion": 39, "version": 1, "refresh": "30s", "time": {"from": "now-1h", "to": "now"},
            "editable": False, "panels": panels}


if __name__ == "__main__":
    OUT.write_text(json.dumps(build(), indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({sum(1 for p in build()['panels'] if p['type'] != 'row')} panels)")
