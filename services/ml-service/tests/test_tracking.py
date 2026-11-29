import pandas as pd

from ml_service.tracking import as_texts


def test_as_texts_reads_text_column() -> None:
    df = pd.DataFrame({"id": [1, 2], "text": ["late fee", "lost payment"]})
    assert as_texts(df) == ["late fee", "lost payment"]


def test_as_texts_falls_back_to_first_column() -> None:
    assert as_texts(pd.DataFrame({0: ["late fee"]})) == ["late fee"]


def test_as_texts_accepts_list_and_series() -> None:
    assert as_texts(["a", "b"]) == ["a", "b"]
    assert as_texts(pd.Series(["a"])) == ["a"]
