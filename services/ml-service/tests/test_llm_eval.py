import pandas as pd
import pytest

from ml_service import llm_eval
from ml_service.data import add_labels

PRODUCTS = ["Mortgage", "Debt collection", "Credit card", "Student loan"]


def _test_frame(n: int = 400) -> pd.DataFrame:
    return add_labels(pd.DataFrame({
        "complaint_id": range(1000, 1000 + n),
        "product": [PRODUCTS[i % 4] for i in range(n)],
        "sub_product": [None] * n,
        "text": [f"complaint {i}" for i in range(n)],
    }))


def test_sample_is_stratified_reproducible_and_shuffled() -> None:
    test = _test_frame()
    a, b = llm_eval.llm_sample(test, n=40), llm_eval.llm_sample(test, n=40)
    assert a["complaint_id"].tolist() == b["complaint_id"].tolist()
    assert len(a) == 40 and a["label"].value_counts().tolist() == [10, 10, 10, 10]
    # shuffled: the first 10 rows are not all one class
    assert a["label"].head(10).nunique() > 1


@pytest.fixture
def pred_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_eval, "PRED_DIR", tmp_path)
    return tmp_path


def test_predictions_round_trip(pred_dir) -> None:
    llm_eval.save_predictions("a_tfidf_logreg", [1, 2], ["Mortgage", "Credit card"], val_macro_f1=0.5, fit_seconds=3.0)
    assert llm_eval.load_predictions("a_tfidf_logreg").to_dict() == {1: "Mortgage", 2: "Credit card"}
    assert llm_eval.load_summary()["a_tfidf_logreg"] == {"val_macro_f1": 0.5, "fit_seconds": 3.0}


def test_results_compare_llm_on_the_same_rows(pred_dir) -> None:
    test = _test_frame(8)
    llm_eval.save_predictions("a_tfidf_logreg", test["complaint_id"], test["label"], val_macro_f1=0.9, fit_seconds=1.0)
    answers = {1000: "Mortgage", 1001: "Mortgage"}  # second one is wrong (Debt collection)

    rows = llm_eval.results_rows(test, answers, sample_size=4, llm_tokens={1000: 300, 1001: 500})
    by_name = {r["model"]: r for r in rows}

    assert by_name["a_tfidf_logreg"]["test_rows"] == 8
    assert by_name["a_tfidf_logreg"]["val_macro_f1"] == 0.9
    partial = by_name["c_groq_zero_shot (partial 2/4)"]
    assert partial["test_rows"] == 2 and partial["test_accuracy"] == 0.5
    assert partial["tokens_per_complaint"] == 400
    assert by_name["a_tfidf_logreg (same 2 rows)"]["test_accuracy"] == 1.0


def test_table_has_a_row_per_result() -> None:
    table = llm_eval.format_table([{"model": "x", "test_rows": 3, "test_macro_f1": 0.5}])
    assert table.splitlines()[2].startswith("| x ")
    assert "0.5000" in table


def test_mean_tokens_ignores_rows_without_counts() -> None:
    assert llm_eval.mean_tokens({1: 300, 2: 500}, [1, 2, 3]) == 400
    assert llm_eval.mean_tokens({}, [1, 2]) is None
