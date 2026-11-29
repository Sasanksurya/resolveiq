import pandas as pd

from ml_service.data import add_labels, deduplicate, split, text_key


def _frame(n: int = 400) -> pd.DataFrame:
    products = ["Mortgage", "Debt collection", "Credit card", "Student loan"]
    return pd.DataFrame(
        {
            "complaint_id": range(n),
            "product": [products[i % 4] for i in range(n)],
            "sub_product": [None] * n,
            "text": [f"complaint number {i}" for i in range(n)],
        }
    )


def test_add_labels_normalises_and_maps_rbi() -> None:
    df = pd.DataFrame(
        {
            "complaint_id": [1, 2],
            "product": ["Credit card or prepaid card", "Mortgage"],
            "sub_product": ["Gift card", "FHA mortgage"],
            "text": ["a", "b"],
        }
    )
    out = add_labels(df)
    assert out["label"].tolist() == ["Prepaid card", "Mortgage"]
    assert out["rbi"].tolist() == ["DIGITAL_BANKING", "LOANS_AND_ADVANCES"]


def test_text_key_ignores_whitespace_differences() -> None:
    assert text_key("my  card\nwas charged") == text_key(" my card was charged ")


def test_deduplicate_keeps_majority_label_then_lowest_id() -> None:
    df = pd.DataFrame(
        {
            "complaint_id": [5, 3, 9, 7, 1],
            "text": ["same", "same", "same", "other", "other"],
            "label": ["Mortgage", "Credit card", "Mortgage", "Student loan", "Mortgage"],
        }
    )
    out = deduplicate(df)
    assert out[["complaint_id", "label"]].values.tolist() == [[1, "Mortgage"], [5, "Mortgage"]]


def test_split_is_reproducible_disjoint_and_stratified() -> None:
    df = add_labels(_frame())
    a, b = split(df), split(df)
    for name in ("train", "val", "test"):
        assert getattr(a, name)["complaint_id"].tolist() == getattr(b, name)["complaint_id"].tolist()
    ids = [set(getattr(a, n)["complaint_id"]) for n in ("train", "val", "test")]
    assert not (ids[0] & ids[1] or ids[0] & ids[2] or ids[1] & ids[2])
    assert sum(map(len, ids)) == len(df)
    assert (len(ids[0]), len(ids[1]), len(ids[2])) == (280, 60, 60)
    assert a.test["label"].value_counts().nunique() == 1  # 15 per class
