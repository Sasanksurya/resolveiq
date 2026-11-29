"""Tests for the cleaning, date-window and sampling steps of ingest_cfpb."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import ingest_cfpb as ic

# Column names exactly as they appear in the Hugging Face snapshot
SOURCE_COLUMNS = [
    "date_received", "product", "sub_product", "issue", "sub_issue",
    "complaint_what_happened", "company_public_response", "company", "state",
    "zip_code", "tags", "consumer_consent_provided", "submitted_via",
    "date_sent_to_company", "company_response", "timely", "consumer_disputed",
    "complaint_id",
]

# Header exactly as it appears in the original CFPB CSV
HEADER = [
    "Date received", "Product", "Sub-product", "Issue", "Sub-issue",
    "Consumer complaint narrative", "Company public response", "Company",
    "State", "ZIP code", "Tags", "Consumer consent provided?", "Submitted via",
    "Date sent to company", "Company response to consumer", "Timely response?",
    "Consumer disputed?", "Complaint ID",
]


def raw_row(cid: int, date: str, narrative: str | None = "Bank charged me twice", **extra: str) -> dict:
    row = {ic.snake_case(h): None for h in HEADER}
    row.update(
        complaint_id=str(cid), date_received=date, date_sent_to_company=date,
        consumer_complaint_narrative=narrative, product="Checking or savings account",
        timely_response="Yes", consumer_disputed="N/A", zip_code="123XX",
    )
    row.update(extra)
    return row


def raw_df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, dtype=object).astype("object")


START = pd.Timestamp("2024-06-15")


# ---------------------------------------------------------------- column names


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Sub-product", "sub_product"),
        ("Timely response?", "timely_response"),
        ("Consumer consent provided?", "consumer_consent_provided"),
        ("ZIP code", "zip_code"),
        ("Complaint ID", "complaint_id"),
    ],
)
def test_snake_case(header: str, expected: str) -> None:
    assert ic.snake_case(header) == expected


def test_snapshot_columns_map_to_schema() -> None:
    assert sorted(ic.to_schema_names(SOURCE_COLUMNS)) == sorted(ic.COLUMNS)


def test_original_cfpb_header_also_maps_to_schema() -> None:
    assert sorted(ic.to_schema_names(HEADER)) == sorted(ic.COLUMNS)


# ---------------------------------------------------------------- date window


def test_window_start_is_two_years_before_newest() -> None:
    assert ic.window_start(pd.Timestamp("2026-11-27")) == pd.Timestamp("2024-11-27")


def test_window_start_handles_leap_day() -> None:
    assert ic.window_start(pd.Timestamp("2028-02-29")) == pd.Timestamp("2026-02-28")


def test_newest_date_across_chunks_ignores_garbage() -> None:
    chunks = iter([
        pd.Series(["2025-01-01", "not a date", None]),
        pd.Series(["2026-11-27", "2020-05-05"]),
    ])
    assert ic.newest_date(chunks) == pd.Timestamp("2026-11-27")


def test_newest_date_raises_when_nothing_parses() -> None:
    with pytest.raises(ValueError):
        ic.newest_date(iter([pd.Series(["bad", None])]))


def test_window_boundary_is_inclusive() -> None:
    df = raw_df([
        raw_row(1, "2024-06-14"),  # one day too old
        raw_row(2, "2024-06-15"),  # exactly on the boundary
        raw_row(3, "2026-01-01"),
    ])
    assert ic.clean_chunk(df, START)["complaint_id"].tolist() == [2, 3]


# ---------------------------------------------------------------- narrative filter


def test_drops_missing_empty_and_whitespace_narratives() -> None:
    df = raw_df([
        raw_row(1, "2025-01-01", narrative=None),
        raw_row(2, "2025-01-01", narrative=""),
        raw_row(3, "2025-01-01", narrative="   \n\t "),
        raw_row(4, "2025-01-01", narrative="  Real complaint text  "),
    ])
    out = ic.clean_chunk(df, START)
    assert out["complaint_id"].tolist() == [4]
    assert out.loc[0, ic.NARRATIVE] == "Real complaint text"


def test_drops_rows_with_bad_id_or_date() -> None:
    df = raw_df([raw_row(1, "garbage"), raw_row(2, "2025-01-01", complaint_id="abc"), raw_row(3, "2025-01-01")])
    assert ic.clean_chunk(df, START)["complaint_id"].tolist() == [3]


def test_removes_duplicate_complaint_ids() -> None:
    df = raw_df([raw_row(7, "2025-01-01"), raw_row(7, "2025-01-01")])
    assert len(ic.clean_chunk(df, START)) == 1


def test_missing_column_raises() -> None:
    df = raw_df([raw_row(1, "2025-01-01")]).drop(columns="product")
    with pytest.raises(ValueError, match="product"):
        ic.clean_chunk(df, START)


# ---------------------------------------------------------------- types


def test_types_after_cleaning() -> None:
    df = raw_df([
        raw_row(1, "2025-03-04", timely_response="Yes", consumer_disputed="No", tags=""),
        raw_row(2, "2025-03-05", timely_response="No", consumer_disputed="N/A"),
    ])
    out = ic.clean_chunk(df, START)
    assert out["date_received"].tolist() == [pd.Timestamp("2025-03-04"), pd.Timestamp("2025-03-05")]
    assert out["timely_response"].tolist() == [True, False]
    assert out["consumer_disputed"].isna().tolist() == [False, True]
    assert out.loc[0, "consumer_disputed"] == False  # noqa: E712 (pandas BooleanDtype)
    assert pd.isna(out.loc[0, "tags"])  # empty string -> NULL
    assert out.loc[0, "zip_code"] == "123XX"  # masked ZIP kept as text
    assert str(out["complaint_id"].dtype) == "Int64"


def test_to_bool_mapping() -> None:
    out = ic.to_bool(pd.Series(["Yes", "no", " YES ", "N/A", None]))
    assert out.tolist()[:3] == [True, False, True]
    assert out.isna().tolist() == [False, False, False, True, True]


def test_to_rows_converts_missing_to_none_and_dates() -> None:
    out = ic.clean_chunk(raw_df([raw_row(1, "2025-03-04", consumer_disputed="N/A")]), START)
    row = dict(zip(ic.COLUMNS, next(ic.to_rows(out))))
    assert row["date_received"] == pd.Timestamp("2025-03-04").date()
    assert row["consumer_disputed"] is None
    assert row["sub_issue"] is None


# ---------------------------------------------------------------- sampling


def cleaned(n: int) -> pd.DataFrame:
    return ic.clean_chunk(raw_df([raw_row(i, "2025-01-01") for i in range(1, n + 1)]), START)


def sample_in_chunks(df: pd.DataFrame, chunk: int, k: int, seed: int) -> pd.DataFrame:
    kept = None
    for i in range(0, len(df), chunk):
        kept = ic.update_sample(kept, df.iloc[i : i + chunk], k, seed)
    return ic.finalize_sample(kept)


def test_sample_capped_at_k() -> None:
    assert len(sample_in_chunks(cleaned(500), chunk=64, k=100, seed=42)) == 100


def test_sample_keeps_everything_when_fewer_than_k() -> None:
    assert len(sample_in_chunks(cleaned(30), chunk=7, k=100, seed=42)) == 30


def test_sample_same_regardless_of_chunk_size() -> None:
    df = cleaned(500)
    a = sample_in_chunks(df, chunk=17, k=100, seed=42)["complaint_id"].tolist()
    b = sample_in_chunks(df, chunk=500, k=100, seed=42)["complaint_id"].tolist()
    assert a == b


def test_sample_depends_on_seed() -> None:
    df = cleaned(500)
    a = set(sample_in_chunks(df, chunk=50, k=100, seed=42)["complaint_id"])
    b = set(sample_in_chunks(df, chunk=50, k=100, seed=7)["complaint_id"])
    assert a != b


def test_sample_dedupes_ids_across_chunks() -> None:
    df = pd.concat([cleaned(50), cleaned(50)], ignore_index=True)
    out = sample_in_chunks(df, chunk=50, k=100, seed=42)
    assert out["complaint_id"].is_unique and len(out) == 50


# ---------------------------------------------------------------- end to end (no network/DB)


def write_snapshot(rows: list[dict], path: Path) -> Path:
    """Write rows (our column names) as a parquet file with the snapshot's names and string types."""
    df = pd.DataFrame(rows).rename(columns=ic.TO_SOURCE)[SOURCE_COLUMNS]
    pq.write_table(pa.Table.from_pandas(df.astype("string"), preserve_index=False), path)
    return path


def test_build_sample_from_parquet(tmp_path: Path) -> None:
    rows = [raw_row(i, "2024-12-24" if i % 2 else "2022-06-01") for i in range(1, 201)]
    rows.append(raw_row(999, "2025-01-02", narrative=""))  # newest row has no narrative
    files = [write_snapshot(rows[:120], tmp_path / "a.parquet"), write_snapshot(rows[120:], tmp_path / "b.parquet")]

    sample, stats = ic.build_sample(files, sample_size=40, seed=42, chunk_size=33)

    assert stats.newest == pd.Timestamp("2025-01-02")  # newest of all rows, narrative or not
    assert stats.start == pd.Timestamp("2023-01-02")
    assert stats.in_window == 100  # odd IDs only; 2022 rows and empty narrative dropped
    assert len(sample) == 40
    assert (sample["complaint_id"] % 2 == 1).all()
    assert list(sample.columns) == ic.COLUMNS
    assert sample["timely_response"].all()  # renamed from "timely" and converted to bool


def test_iter_chunks_reads_only_requested_columns(tmp_path: Path) -> None:
    f = write_snapshot([raw_row(1, "2025-01-01")], tmp_path / "a.parquet")
    chunk = next(ic.iter_chunks([f], 10, ["date_received", ic.NARRATIVE]))
    assert list(chunk.columns) == ["date_received", ic.NARRATIVE]
