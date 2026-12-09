"""RBI retrieval flow: metrics, the in-memory store, MLflow logging + regression flag (no ml-service)."""

from __future__ import annotations

import rbi_retrieval_flow as f
from riq_pipeline.rbi_clauses import load_clauses


def test_recall_and_reciprocal_rank() -> None:
    assert f.recall_at(["a", "b", "c"], "c", 3) == 1.0 and f.recall_at(["a", "b", "c"], "c", 2) == 0.0
    assert f.reciprocal_rank(["a", "b"], "b") == 0.5 and f.reciprocal_rank([], "b") == 0.0


def test_memory_store_ranks_by_cosine_within_the_allowed_rules() -> None:
    clauses = load_clauses()
    vectors = [[1.0, 0.0] if c.id == "TAT2019-ATM-1A" else [0.0, 1.0] for c in clauses]
    store = f.MemoryStore(clauses, vectors)
    assert store.nearest([1.0, 0.0], ["TAT_2019"], 3)[0] == "TAT2019-ATM-1A"
    assert all(c.startswith("IOS") for c in store.nearest([1.0, 0.0], ["IOS_2021"], 5))
    assert f.MemoryStore(clauses, None).nearest([1.0, 0.0], ["TAT_2019"], 3) == []


def test_golden_cases_with_a_clause_cover_three_languages() -> None:
    cases = f.load_cases.fn()
    assert len(cases) >= 80 and {c["language"] for c in cases} == {"en", "hi-en", "te-en"}


def test_fee_cases_pass_their_loan_date_and_account_type_to_retrieval() -> None:
    cases = {c["id"]: c for c in f.load_cases.fn()}
    old, new, savings = (f.case_facts(cases[i]) for i in ("G143", "G124", "G181"))
    assert old.loan_sanctioned_on.year == 2022 and new.loan_sanctioned_on.year == 2026
    assert old.loan_type and new.loan_type and savings.account_type == "savings"
    for cid, expected in (("G143", "RBC2025-327"), ("G124", "RBC2025-348-5"), ("G181", "RBC2025-160-1"),
                          ("G097", "RBC2025-63-2")):
        out = f.evaluate.fn(f.load_clauses.fn(), None, [cases[cid]], None, 5)
        assert cases[cid]["expected"]["clause_id"] == expected and out["metrics"]["recall_at_5"] == 1.0, cid


def test_bm25_only_flow_logs_recall_and_flags_a_drop(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path / 'mlflow.db'}")
    monkeypatch.setenv("PREFECT_HOME", str(tmp_path / "prefect"))
    out = f.rbi_retrieval(ml_url=None, k=5)
    assert out["mode"] == "bm25" and out["metrics"]["recall_at_5"] >= 0.9 and not out["regression"]
    worse = {**out, "metrics": {**out["metrics"], "recall_at_5": out["metrics"]["recall_at_5"] - 0.1}}
    logged = f.log_to_mlflow.fn(worse, None)
    assert logged["regression"] and logged["previous"] == out["metrics"]["recall_at_5"]
