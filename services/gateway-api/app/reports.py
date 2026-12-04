"""Read-only numbers for the dashboard, the RBI-style MIS report and the Quality page.

Every figure is counted or summed by SQL or Python; the console only displays them.
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path

import yaml

from app.observability import rbi_days

DONE = "status IN ('approved', 'edited_and_approved')"
TOTAL = "(draft->'facts'->>'total')::numeric"

DASHBOARD_SQL = f"""
SELECT count(*) AS total,
  count(*) FILTER (WHERE NOT {DONE}) AS open,
  count(*) FILTER (WHERE {DONE}) AS resolved,
  count(*) FILTER (WHERE status = 'pending_checker') AS with_checker,
  count(*) FILTER (WHERE NOT {DONE} AND created_at < now() - make_interval(days => %(due)s)) AS breached,
  count(*) FILTER (WHERE NOT {DONE} AND created_at < now() - make_interval(days => %(risk)s)
                   AND created_at >= now() - make_interval(days => %(due)s)) AS at_risk,
  count(*) FILTER (WHERE status IN ('received', 'processing')
                   AND updated_at < now() - make_interval(mins => %(stall)s)) AS stalled,
  coalesce(sum({TOTAL}) FILTER (WHERE NOT {DONE}), 0)::numeric(14,2) AS open_amount,
  coalesce(sum({TOTAL}) FILTER (WHERE {DONE}), 0)::numeric(14,2) AS resolved_amount
FROM riq.cases
"""

# Dates are Indian calendar days. A case is "disposed" on the day it was approved.
MIS_SQL = f"""
WITH c AS (
  SELECT coalesce(rbi_category, 'UNCLASSIFIED') AS category,
         (created_at AT TIME ZONE 'Asia/Kolkata')::date AS received,
         CASE WHEN {DONE} THEN (decided_at AT TIME ZONE 'Asia/Kolkata')::date END AS disposed
  FROM riq.cases)
SELECT category,
  count(*) FILTER (WHERE received < %(start)s AND (disposed IS NULL OR disposed >= %(start)s)) AS pending_start,
  count(*) FILTER (WHERE received BETWEEN %(start)s AND %(end)s) AS received,
  count(*) FILTER (WHERE disposed BETWEEN %(start)s AND %(end)s) AS disposed,
  count(*) FILTER (WHERE received <= %(end)s AND (disposed IS NULL OR disposed > %(end)s)) AS pending_end,
  count(*) FILTER (WHERE received < %(old)s AND (disposed IS NULL OR disposed > %(end)s)) AS pending_over_limit
FROM c GROUP BY category ORDER BY category
"""
MIS_COLUMNS = ("pending_start", "received", "disposed", "pending_end", "pending_over_limit")


def dashboard(repo, stall: int) -> dict:
    due, risk = rbi_days()
    with repo.pool.connection() as conn:
        totals = conn.execute(DASHBOARD_SQL, {"due": due, "risk": risk, "stall": stall}).fetchone()
        groups = {}
        for name, expr, where in (("by_status", "status", "true"),
                                  ("by_category", "coalesce(rbi_category, 'UNCLASSIFIED')", "true"),
                                  ("by_level", "escalation_level::text", "status = 'escalated'")):
            rows = conn.execute(f"SELECT {expr} AS key, count(*) AS count FROM riq.cases WHERE {where} "
                                "GROUP BY 1 ORDER BY 2 DESC, 1").fetchall()
            groups[name] = rows
    return {**totals, **groups, "resolution_days": due}


def mis(repo, start: date, end: date) -> dict:
    days = rbi_days()[0]
    with repo.pool.connection() as conn:
        rows = conn.execute(MIS_SQL, {"start": start, "end": end, "old": end - timedelta(days=days)}).fetchall()
    return {"start": start, "end": end, "limit_days": days, "rows": rows,
            "totals": {c: sum(r[c] for r in rows) for c in MIS_COLUMNS}}


def _repo_file(relative: str) -> Path:
    base = os.environ.get("QUALITY_ROOT")
    return Path(base) / relative if base else Path(__file__).resolve().parents[3] / relative


def quality() -> dict:
    """The last committed evaluation run (eval/baseline.json) against its floors and ceilings."""
    try:
        baseline = json.loads(_repo_file("eval/baseline.json").read_text(encoding="utf-8"))
        limits = yaml.safe_load(_repo_file("eval/thresholds.yaml").read_text(encoding="utf-8"))
        rules = yaml.safe_load(_repo_file("config/quality_rules.yaml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"run_at": None, "metrics": []}
    lower = set(rules["lower_is_better"])
    rows = []
    for group, label in (("metrics", "full"), ("subset_metrics", "subset")):
        for name, limit in (limits.get(group) or {}).items():
            value = baseline.get(group, {}).get(name)
            ceiling = name in lower
            passed = None if value is None else (value <= limit if ceiling else value >= limit)
            rows.append({"name": name, "set": label, "value": value, "limit": limit,
                         "kind": "ceiling" if ceiling else "floor", "passed": passed})
    return {"run_at": baseline.get("run_at"), "metrics": rows}
