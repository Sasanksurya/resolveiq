"""The eval gate: compare a scorecard run with the committed baseline.

    uv run python -m riq_eval.compare                      # reports/scorecard.json vs baseline.json
    uv run python -m riq_eval.compare --section subset_metrics

Fails (exit 1) when a metric gets worse than the baseline by more than its
tolerance, or crosses a floor/ceiling in eval/thresholds.yaml (optional; set
from the first valid run). An invalid run (cache misses) also fails. Writes a
Markdown table to $GITHUB_STEP_SUMMARY when it is set.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from riq_eval.scorecard import BASELINE_PATH, LABELS, REPORT_DIR

THRESHOLDS_PATH = BASELINE_PATH.parent / "thresholds.yaml"
RULES_PATH = BASELINE_PATH.parents[1] / "config" / "quality_rules.yaml"  # shared with ml_service/quality.py


def _rules() -> dict:
    import yaml

    return yaml.safe_load(RULES_PATH.read_text(encoding="utf-8"))


_R = _rules()
LOWER_IS_BETTER = set(_R["lower_is_better"])
NOT_GATED = set(_R["not_gated"])
RATE_TOLERANCE = float(_R["rate_tolerance"])
COUNT_TOLERANCE = int(_R["count_tolerance"])
LLM_RATE_TOLERANCE = float(_R.get("llm_rate_tolerance", _R["rate_tolerance"]))
LLM_PREFIXES = ("judge_", "draft_", "faithfulness", "correct_rule_cited")


def load_thresholds(path: Path = THRESHOLDS_PATH) -> dict:
    if not path.exists():
        return {}
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def compare(current: dict, baseline: dict, thresholds: dict | None = None) -> list[tuple[str, str, str, str]]:
    """Rows of (metric, baseline, current, verdict). Verdict starts with FAIL on a regression."""
    thresholds = thresholds or {}
    rows = []
    for key in sorted(set(baseline) | set(thresholds)):
        if key in NOT_GATED:
            continue
        base, now = baseline.get(key), current.get(key)
        verdict = "ok"
        if now is None:
            verdict = "FAIL: missing" if base is not None else "ok (not measured)"
        else:
            lower = key in LOWER_IS_BETTER
            rate_tol = LLM_RATE_TOLERANCE if key.startswith(LLM_PREFIXES) else RATE_TOLERANCE
            tol = COUNT_TOLERANCE if isinstance(now, int) and not isinstance(now, bool) else rate_tol
            if base is not None and ((now > base + tol) if lower else (now < base - tol)):
                verdict = f"FAIL: worse than baseline by more than {tol}"
            limit = thresholds.get(key)
            if limit is not None and ((now > limit) if lower else (now < limit)):
                verdict = f"FAIL: {'above ceiling' if lower else 'below floor'} {limit}"
        rows.append((key, str(base), str(now), verdict))
    return rows


def render(rows: list[tuple[str, str, str, str]], valid: bool) -> str:
    lines = ["## Eval gate", "", f"Run valid (no LLM cache misses): **{valid}**", "",
             "| Metric | Baseline | This run | Verdict |", "|---|---|---|---|"]
    lines += [f"| {LABELS.get(k, k)} | {b} | {c} | {v} |" for k, b, c, v in rows]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--section", default="metrics", choices=["metrics", "subset_metrics"])
    parser.add_argument("--run", type=Path, default=REPORT_DIR / "scorecard.json")
    args = parser.parse_args(argv)
    if not BASELINE_PATH.exists():
        print("::notice::no eval/baseline.json yet: nothing to compare against (gate skipped)")
        return 0
    run = json.loads(args.run.read_text(encoding="utf-8"))
    if run.get("llm") == "mock":
        print("EVAL GATE: FAIL (a --mock-llm run is not comparable with the baseline)")
        return 1
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8")).get(args.section)
    if baseline is None:
        print(f"::notice::baseline has no {args.section}: gate skipped")
        return 0
    rows = compare(run.get(args.section) or {}, baseline, load_thresholds().get(args.section))
    md = render(rows, bool(run.get("valid")))
    print(md)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md)
    failed = [r for r in rows if r[3].startswith("FAIL")] or ([] if run.get("valid") else [("run", "", "", "FAIL")])
    print("EVAL GATE:", "PASS" if not failed else f"FAIL ({len(failed)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
