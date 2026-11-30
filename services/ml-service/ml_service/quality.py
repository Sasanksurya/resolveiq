"""Quality over time: log each evaluation report as an MLflow run, alert on a regression.

    uv run python -m ml_service.quality log ../../eval/reports/scorecard.json            # scorecard
    uv run python -m ml_service.quality log judge.json --source judge                     # LLM-as-judge
    uv run python -m ml_service.quality log ragas.json --source ragas                     # RAGAS
    uv run python -m ml_service.quality history [--source scorecard]                      # table of runs

A report is JSON with a `metrics` dict of numbers (and optionally `subset_metrics`, `run_at`,
`valid`, `llm`, `prompts`). Each one becomes a run in the MLflow experiment `riq-quality`
(same SQLite store as the classifier, or MLFLOW_TRACKING_URI): metrics as MLflow metrics,
prompt versions and the git commit as params, the report as an artifact.

Regression alert: the new run is compared with the latest earlier *comparable* run (same
source and same `llm` mode, valid). The rules are config/quality_rules.yaml (shared with the
CI eval gate): a rate may drop by 2 points, a bad count may not grow. On a regression the run
is tagged `regression=true`, an alert file is written (QUALITY_ALERT_DIR, default
artifacts/alerts/), and `log` exits with code 3, so a cron job or CI step fails loudly.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

from ml_service.data import SERVICE_ROOT

REPO = SERVICE_ROOT.parents[1]
RULES = REPO / "config" / "quality_rules.yaml"
EXPERIMENT = "riq-quality"
ALERT_EXIT = 3


def tracking_uri() -> str:
    from ml_service.tracking import TRACKING_URI

    return os.environ.get("MLFLOW_TRACKING_URI") or TRACKING_URI


def rules() -> dict:
    return yaml.safe_load(RULES.read_text(encoding="utf-8"))


def flatten(report: dict) -> dict[str, float]:
    """Numeric metrics only: `metrics.x` -> x, `subset_metrics.x` -> subset.x (nested dicts skipped)."""
    out: dict[str, float] = {}
    for section, prefix in (("metrics", ""), ("subset_metrics", "subset.")):
        for key, value in (report.get(section) or {}).items():
            if isinstance(value, bool) or not isinstance(value, int | float):
                continue
            out[prefix + key] = float(value)
    return out


def count_keys(report: dict) -> set[str]:
    """Metrics that are counts (ints in the report): they use the count tolerance, like compare.py."""
    out = set()
    for section, prefix in (("metrics", ""), ("subset_metrics", "subset.")):
        out |= {prefix + k for k, v in (report.get(section) or {}).items()
                if isinstance(v, int) and not isinstance(v, bool)}
    return out


def regressions(current: dict[str, float], previous: dict[str, float], counts: set[str] = frozenset(),
                r: dict | None = None) -> list[str]:
    """Human-readable lines, one per metric that got worse by more than its tolerance."""
    r = r or rules()
    lower, skip = set(r["lower_is_better"]), set(r["not_gated"])
    found = []
    for key, now in sorted(current.items()):
        base_key = key.removeprefix("subset.")
        if base_key in skip or key not in previous:
            continue
        before = previous[key]
        tol = float(r["count_tolerance"]) if key in counts else float(r["rate_tolerance"])
        worse = (now > before + tol) if base_key in lower else (now < before - tol)
        if worse:
            found.append(f"{key}: {before:g} -> {now:g} ({'higher' if base_key in lower else 'lower'} is worse; "
                         f"tolerance {tol:g})")
    return found


def _git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _setup():
    import mlflow

    mlflow.set_tracking_uri(tracking_uri())
    if mlflow.get_experiment_by_name(EXPERIMENT) is None:
        mlflow.create_experiment(EXPERIMENT)
    mlflow.set_experiment(EXPERIMENT)
    return mlflow


def previous_run(mlflow, source: str, llm: str):
    runs = mlflow.search_runs(experiment_names=[EXPERIMENT], output_format="list",
                              filter_string=f"params.source = '{source}' and params.llm = '{llm}' "
                                            "and params.valid = 'True'",
                              order_by=["attributes.start_time DESC"], max_results=1)
    return runs[0] if runs else None


def log_report(path: Path, source: str = "scorecard", alert_dir: Path | None = None) -> dict:
    """Log one report; returns {"run_id", "metrics", "regressions", "alert"}."""
    report = json.loads(path.read_text(encoding="utf-8"))
    metrics = flatten(report)
    if not metrics:
        raise SystemExit(f"{path}: no numeric metrics found")
    mlflow = _setup()
    llm, valid = str(report.get("llm", "cache")), bool(report.get("valid", True))
    prev = previous_run(mlflow, source, llm)
    prev_metrics = dict(prev.data.metrics) if prev else {}
    found = regressions(metrics, prev_metrics, count_keys(report)) if prev and valid else []
    with mlflow.start_run(run_name=f"{source}-{report.get('run_at') or datetime.now(UTC).isoformat()}") as run:
        mlflow.log_params({"source": source, "llm": llm, "valid": str(valid), "cases": report.get("cases"),
                           "run_at": report.get("run_at"), "git_commit": _git_commit(),
                           **{f"prompt.{k}": v for k, v in (report.get("prompts") or {}).items()}})
        mlflow.log_metrics(metrics)
        mlflow.set_tags({"regression": str(bool(found)).lower(),
                         "compared_with": prev.info.run_id if prev else "none"})
        mlflow.log_artifact(str(path), artifact_path="report")
        run_id = run.info.run_id
    alert = None
    if found:
        alert_dir = alert_dir or Path(os.environ.get("QUALITY_ALERT_DIR") or SERVICE_ROOT / "artifacts" / "alerts")
        alert_dir.mkdir(parents=True, exist_ok=True)
        alert = alert_dir / f"quality-alert-{run_id[:8]}.md"
        alert.write_text(f"# Quality regression ({source}, llm={llm})\n\nRun `{run_id}` vs previous `"
                         f"{prev.info.run_id}`:\n\n" + "\n".join(f"- {line}" for line in found) + "\n",
                         encoding="utf-8")
    return {"run_id": run_id, "metrics": metrics, "regressions": found, "alert": alert}


def history(source: str | None = None, limit: int = 20) -> list[dict]:
    mlflow = _setup()
    runs = mlflow.search_runs(experiment_names=[EXPERIMENT], output_format="list",
                              filter_string=f"params.source = '{source}'" if source else "",
                              order_by=["attributes.start_time DESC"], max_results=limit)
    return [{"run_id": r.info.run_id[:8], "source": r.data.params.get("source"), "llm": r.data.params.get("llm"),
             "regression": r.data.tags.get("regression"), **r.data.metrics} for r in runs]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_log = sub.add_parser("log")
    p_log.add_argument("report", type=Path)
    p_log.add_argument("--source", default="scorecard", choices=["scorecard", "judge", "ragas"])
    p_hist = sub.add_parser("history")
    p_hist.add_argument("--source")
    p_hist.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)
    if args.cmd == "history":
        for row in history(args.source, args.limit):
            print(json.dumps(row))
        return 0
    result = log_report(args.report, args.source)
    print(f"logged run {result['run_id']} ({len(result['metrics'])} metrics) to {tracking_uri()}")
    if result["regressions"]:
        print("QUALITY ALERT:", *result["regressions"], sep="\n  ")
        print(f"alert written to {result['alert']}")
        return ALERT_EXIT
    print("no regression vs the previous comparable run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
