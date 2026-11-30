"""Classifier promotion gate: macro-F1 must improve, no category may drop past the threshold."""

from __future__ import annotations

import mlflow
import mlflow.pyfunc
import pytest
from ml_service import promotion

R = {"alias": "champion", "metric": "test_macro_f1", "min_macro_f1_gain": 0.0, "max_category_drop": 0.03}
NAME = "riq-test-classifier"


def m(macro: float, **per: float) -> dict[str, float]:
    return {"test_macro_f1": macro} | {f"test_f1.{k}": v for k, v in per.items()}


def test_rules_file_is_loaded() -> None:
    assert promotion.rules() == R


def test_first_version_is_promoted() -> None:
    assert promotion.decide(m(0.7, A=0.7), None, R).promote


def test_better_everywhere_is_promoted() -> None:
    d = promotion.decide(m(0.80, A=0.80, B=0.80), m(0.75, A=0.75, B=0.75), R)
    assert d.promote and "+0.0500" in d.reasons[0]


def test_small_category_dip_within_threshold_is_allowed() -> None:
    assert promotion.decide(m(0.80, A=0.90, B=0.72), m(0.75, A=0.75, B=0.74), R).promote


def test_better_macro_but_one_category_collapses_is_rejected() -> None:
    d = promotion.decide(m(0.80, A=0.95, B=0.65), m(0.75, A=0.75, B=0.75), R)
    assert not d.promote and any("B F1 0.7500 -> 0.6500" in x for x in d.reasons)


def test_a_category_missing_from_the_candidate_counts_as_zero() -> None:
    assert not promotion.decide(m(0.9, A=0.9), m(0.8, A=0.8, B=0.8), R).promote


def test_equal_or_worse_macro_is_rejected() -> None:
    assert not promotion.decide(m(0.75, A=0.75), m(0.75, A=0.75), R).promote
    assert not promotion.decide(m(0.70, A=0.80), m(0.75, A=0.75), R).promote


def test_no_per_category_metrics_is_rejected() -> None:
    assert not promotion.decide({"test_macro_f1": 0.99}, m(0.5, A=0.5), R).promote


def test_eval_metrics_matches_train_macro_f1() -> None:
    from ml_service.models import macro_f1

    truth, pred = ["a", "a", "b", "c", "c"], ["a", "b", "b", "c", "a"]
    got = promotion.eval_metrics(truth, pred)
    assert got["test_macro_f1"] == pytest.approx(macro_f1(truth, pred))
    assert set(got) == {"test_macro_f1", "test_f1.a", "test_f1.b", "test_f1.c"}
    assert promotion.metric_key("Credit card or prepaid card") == "test_f1.Credit card or prepaid card"
    assert promotion.metric_key("Debt (collection)") == "test_f1.Debt _collection_"


class Echo(mlflow.pyfunc.PythonModel):
    def predict(self, context, model_input, params=None):
        return list(model_input)


def register(metrics: dict[str, float]) -> str:
    with mlflow.start_run():
        mlflow.log_metrics(metrics)
        info = mlflow.pyfunc.log_model(name="model", python_model=Echo(), registered_model_name=NAME)
    return str(info.registered_model_version)


@pytest.fixture
def registry(tmp_path, monkeypatch):
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment("promotion-test")
    yield
    mlflow.set_tracking_uri(None)


def test_registry_flow_moves_the_alias_and_tags_each_verdict(registry, capsys) -> None:
    v1 = register(m(0.70, A=0.70, B=0.70))
    v2 = register(m(0.75, A=0.76, B=0.74))
    v3 = register(m(0.80, A=0.95, B=0.65))          # macro up, B collapses
    assert promotion.main(["check", "--version", v1, "--name", NAME]) == 0
    assert promotion.main(["check", "--version", v2, "--name", NAME]) == 0
    assert promotion.main(["check", "--version", v3, "--name", NAME, "--dry-run"]) == promotion.REJECT_EXIT
    assert promotion.status(NAME)["versions"][2]["promotion"] == "unchecked"   # dry run wrote nothing
    assert promotion.main(["check", "--version", v3, "--name", NAME]) == promotion.REJECT_EXIT
    st = promotion.status(NAME)
    assert st["champion"] == v2
    assert [v["promotion"] for v in st["versions"]] == ["promoted", "promoted", "rejected"]
    assert "B F1" in st["versions"][2]["reasons"]
    assert "REJECTED" in capsys.readouterr().out
