"""Quality tracking in MLflow + regression alert (temporary SQLite store, no network)."""

from __future__ import annotations

import json

import pytest
from ml_service import quality

REPORT = {"run_at": "2026-11-30T10:00:00+00:00", "cases": 300, "valid": True, "llm": "cache",
          "prompts": {"draft_reply": 1, "classify_second_opinion": 1},
          "metrics": {"category_accuracy": 0.91, "mistakes_caught": 0.88, "false_blame_rate": 0.01,
                      "pii_values_leaked": 0, "latency_ms_p95": 950, "stage_ms_p95": {"classify": 40}},
          "subset_metrics": {"category_accuracy": 0.9}}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path / 'mlflow.db'}")
    monkeypatch.setenv("QUALITY_ALERT_DIR", str(tmp_path / "alerts"))
    return tmp_path


def write(tmp_path, name, report):
    p = tmp_path / name
    p.write_text(json.dumps(report))
    return p


def test_flatten_keeps_numbers_only() -> None:
    flat = quality.flatten(REPORT)
    assert flat["category_accuracy"] == 0.91 and flat["subset.category_accuracy"] == 0.9
    assert "stage_ms_p95" not in flat
    assert quality.count_keys(REPORT) == {"pii_values_leaked", "latency_ms_p95"}


def test_rules_match_the_ci_gate() -> None:
    r = quality.rules()
    assert r["rate_tolerance"] == 0.02 and "false_blame_rate" in r["lower_is_better"]


def test_regression_rules() -> None:
    prev = quality.flatten(REPORT)
    same_ish = {**prev, "category_accuracy": 0.895}                        # -1.5 points: noise
    assert quality.regressions(same_ish, prev, quality.count_keys(REPORT)) == []
    worse = {**prev, "category_accuracy": 0.80, "false_blame_rate": 0.05, "pii_values_leaked": 1.0,
             "latency_ms_p95": 5000.0}                                      # latency is not gated
    found = quality.regressions(worse, prev, quality.count_keys(REPORT))
    assert [f.split(":")[0] for f in found] == ["category_accuracy", "false_blame_rate", "pii_values_leaked"]


def test_log_twice_then_alert_on_a_drop(store) -> None:
    first = quality.log_report(write(store, "a.json", REPORT))
    assert first["regressions"] == [] and first["alert"] is None
    second = quality.log_report(write(store, "b.json", REPORT))
    assert second["regressions"] == []
    dropped = {**REPORT, "metrics": {**REPORT["metrics"], "mistakes_caught": 0.70}}
    third = quality.log_report(write(store, "c.json", dropped))
    assert third["regressions"] and third["alert"].exists()
    assert "mistakes_caught: 0.88 -> 0.7" in third["alert"].read_text()
    rows = quality.history("scorecard")
    assert [r["regression"] for r in rows] == ["true", "false", "false"]
    assert rows[0]["mistakes_caught"] == 0.70


def test_mock_runs_are_only_compared_with_mock_runs(store) -> None:
    quality.log_report(write(store, "real.json", REPORT))
    mock = {**REPORT, "llm": "mock", "metrics": {**REPORT["metrics"], "category_accuracy": 0.10}}
    assert quality.log_report(write(store, "mock.json", mock))["regressions"] == []   # no mock history yet


def test_cli_exit_code_on_alert(store) -> None:
    assert quality.main(["log", str(write(store, "a.json", REPORT))]) == 0
    dropped = {**REPORT, "metrics": {**REPORT["metrics"], "category_accuracy": 0.5}}
    assert quality.main(["log", str(write(store, "b.json", dropped))]) == quality.ALERT_EXIT
