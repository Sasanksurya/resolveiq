"""Ingest CFPB consumer complaints (with narratives) into Postgres.

CFPB announced on 14 Aug 2026 that it would stop publishing complaint narratives
(they were removed from the published data from Release 24, Sep 2026), so this
uses a point-in-time parquet snapshot of the database on Hugging Face, pinned
to one commit. See docs/data_notes.md.

Steps:
1. Download the snapshot's parquet files to data/raw/ (skipping files that exist).
2. Pass 1: read only the date column to find the newest complaint date.
3. Pass 2: clean each batch, keep rows that have a narrative and fall within
   2 years of that newest date, and keep a fixed-seed sample of up to N rows.
4. Replace the contents of the cfpb_complaints table with the sample.

The snapshot is several GB uncompressed, so it is streamed in batches and
never fully loaded into memory.

Usage:
    uv run python ingest_cfpb.py [--sample-size 100000] [--seed 42]
"""

from __future__ import annotations

import argparse
import logging
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import psycopg
import pyarrow.parquet as pq
import requests
from dotenv import load_dotenv

HF_DATASET = "davidheineman/consumer-finance-complaints-large"
HF_REVISION = "44cfa170a402e254407470275ce05d7dcaccde30"  # pinned snapshot commit
HF_FILES = [f"data/train-{i:05d}-of-00011.parquet" for i in range(11)]
REPO_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = REPO_ROOT / "data" / "raw"
SNAPSHOT_DIR = RAW_DIR / "hf_davidheineman_consumer-finance-complaints-large"
TABLE = "cfpb_complaints"

DEFAULT_SAMPLE_SIZE = 100_000
DEFAULT_SEED = 42
DEFAULT_CHUNK_SIZE = 50_000
WINDOW_YEARS = 2

DATE_COLUMNS = ["date_received", "date_sent_to_company"]
BOOL_COLUMNS = ["timely_response", "consumer_disputed"]
NARRATIVE = "consumer_complaint_narrative"

# Column name -> Postgres type. Order here is the table's column order.
SCHEMA: dict[str, str] = {
    "complaint_id": "bigint PRIMARY KEY",
    "date_received": "date NOT NULL",
    "product": "text",
    "sub_product": "text",
    "issue": "text",
    "sub_issue": "text",
    NARRATIVE: "text NOT NULL",
    "company_public_response": "text",
    "company": "text",
    "state": "text",
    "zip_code": "text",  # often masked, e.g. "123XX", so not numeric
    "tags": "text",
    "consumer_consent_provided": "text",
    "submitted_via": "text",
    "date_sent_to_company": "date",
    "company_response_to_consumer": "text",
    "timely_response": "boolean",
    "consumer_disputed": "boolean",  # "N/A" for newer complaints -> NULL
}
COLUMNS = list(SCHEMA)

# Snapshot column name -> our column name, where they differ.
SOURCE_RENAMES = {
    "complaint_what_happened": NARRATIVE,
    "company_response": "company_response_to_consumer",
    "timely": "timely_response",
}
TO_SOURCE = {ours: src for src, ours in SOURCE_RENAMES.items()}

log = logging.getLogger("ingest_cfpb")


# ---------------------------------------------------------------- download


def download_file(url: str, dest: Path) -> None:
    """Stream url to dest via a .part file, so only complete files get the real name."""
    part = dest.with_suffix(dest.suffix + ".part")
    with requests.get(url, stream=True, timeout=60) as resp:
        resp.raise_for_status()
        with part.open("wb") as fh:
            for block in resp.iter_content(chunk_size=1 << 20):
                fh.write(block)
    part.rename(dest)


def download_snapshot(dest_dir: Path = SNAPSHOT_DIR) -> list[Path]:
    """Download the pinned snapshot's parquet files, skipping any already present."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in HF_FILES:
        dest = dest_dir / Path(name).name
        if dest.exists():
            log.info("Using existing %s", dest.name)
        else:
            url = f"https://huggingface.co/datasets/{HF_DATASET}/resolve/{HF_REVISION}/{name}"
            log.info("Downloading %s", url)
            download_file(url, dest)
        paths.append(dest)
    return paths


# ---------------------------------------------------------------- reading


def snake_case(name: str) -> str:
    """'Sub-product' -> 'sub_product', 'Timely response?' -> 'timely_response'."""
    return re.sub(r"[^0-9a-z]+", "_", name.strip().lower()).strip("_")


def to_schema_names(columns: list[str]) -> list[str]:
    """Map snapshot column names onto our table's column names."""
    return [SOURCE_RENAMES.get(snake_case(c), snake_case(c)) for c in columns]


def iter_chunks(
    files: list[Path], chunk_size: int, usecols: list[str] | None = None
) -> Iterator[pd.DataFrame]:
    """Yield string batches from the parquet files, with our column names.

    usecols uses our column names. Parquet stores each column separately,
    so reading only a few columns skips the rest of the file.
    """
    source_cols = [TO_SOURCE.get(c, c) for c in usecols] if usecols else None
    for path in files:
        for batch in pq.ParquetFile(path).iter_batches(batch_size=chunk_size, columns=source_cols):
            chunk = batch.to_pandas().astype(object)
            chunk.columns = to_schema_names(list(chunk.columns))
            yield chunk


# ---------------------------------------------------------------- cleaning


def parse_dates(values: pd.Series) -> pd.Series:
    """Parse ISO dates (YYYY-MM-DD); unparseable values become NaT."""
    return pd.to_datetime(values, format="ISO8601", errors="coerce").dt.normalize()


def newest_date(dates: Iterator[pd.Series]) -> pd.Timestamp:
    """Max over an iterator of raw date-string series."""
    newest = pd.NaT
    for chunk in dates:
        chunk_max = parse_dates(chunk).max()
        if pd.notna(chunk_max) and (pd.isna(newest) or chunk_max > newest):
            newest = chunk_max
    if pd.isna(newest):
        raise ValueError("No parseable 'Date received' values found")
    return newest


def window_start(newest: pd.Timestamp, years: int = WINDOW_YEARS) -> pd.Timestamp:
    """First day included in the window: newest date minus `years` years."""
    return newest - pd.DateOffset(years=years)


def to_bool(values: pd.Series) -> pd.Series:
    """'Yes' -> True, 'No' -> False, anything else (e.g. 'N/A', blank) -> NA."""
    mapped = values.str.strip().str.lower().map({"yes": True, "no": False})
    return mapped.astype("boolean")


def clean_chunk(raw: pd.DataFrame, start: pd.Timestamp) -> pd.DataFrame:
    """Clean one chunk and keep rows with a narrative received on/after start."""
    missing = set(COLUMNS) - set(raw.columns)
    if missing:
        raise ValueError(f"CSV is missing expected columns: {sorted(missing)}")
    df = raw[COLUMNS].copy()

    # Text: strip whitespace, empty strings -> NA
    text_cols = [c for c in COLUMNS if c not in DATE_COLUMNS + BOOL_COLUMNS]
    for col in text_cols:
        df[col] = df[col].str.strip().replace("", pd.NA)

    for col in DATE_COLUMNS:
        df[col] = parse_dates(df[col])
    for col in BOOL_COLUMNS:
        df[col] = to_bool(df[col])
    df["complaint_id"] = pd.to_numeric(df["complaint_id"], errors="coerce").astype("Int64")

    keep = (
        df[NARRATIVE].notna()
        & df["complaint_id"].notna()
        & df["date_received"].notna()
        & (df["date_received"] >= start)
    )
    return df[keep].drop_duplicates("complaint_id").reset_index(drop=True)


# ---------------------------------------------------------------- sampling


def sample_keys(ids: pd.Series, seed: int) -> pd.Series:
    """A pseudo-random uint64 per complaint ID that depends only on (id, seed).

    IDs are hashed as strings: pandas only applies hash_key to text values,
    so hashing the integers directly would silently ignore the seed.
    """
    key = f"{seed:016d}"[-16:]
    return pd.util.hash_pandas_object(ids.astype(str), index=False, hash_key=key)


def update_sample(kept: pd.DataFrame | None, chunk: pd.DataFrame, k: int, seed: int) -> pd.DataFrame:
    """Keep the k rows with the smallest random keys seen so far (bottom-k sample).

    Because each row's key depends only on its ID and the seed, the final sample
    is the same however the file is chunked, and memory stays at about k rows.
    """
    chunk = chunk.assign(_key=sample_keys(chunk["complaint_id"], seed).to_numpy())
    combined = chunk if kept is None else pd.concat([kept, chunk], ignore_index=True)
    combined = combined.drop_duplicates("complaint_id")
    return combined.sort_values(["_key", "complaint_id"]).head(k).reset_index(drop=True)


def finalize_sample(kept: pd.DataFrame | None) -> pd.DataFrame:
    if kept is None:
        return pd.DataFrame(columns=COLUMNS)
    return kept.drop(columns="_key").sort_values("complaint_id").reset_index(drop=True)


# ---------------------------------------------------------------- loading


def create_table_sql() -> str:
    cols = ",\n    ".join(f"{name} {sqltype}" for name, sqltype in SCHEMA.items())
    return f"CREATE TABLE IF NOT EXISTS {TABLE} (\n    {cols}\n)"


def to_rows(df: pd.DataFrame) -> Iterator[tuple]:
    """Rows as Python values for COPY, with NA/NaT -> None and dates as date."""
    out = df[COLUMNS].astype(object)
    for col in DATE_COLUMNS:
        out[col] = df[col].dt.date.astype(object)
    out = out.where(df[COLUMNS].notna(), None)
    yield from out.itertuples(index=False, name=None)


def load(df: pd.DataFrame, database_url: str) -> None:
    """Replace the table contents with df in one transaction."""
    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        cur.execute(create_table_sql())
        cur.execute(f"CREATE INDEX IF NOT EXISTS {TABLE}_date_idx ON {TABLE} (date_received)")
        cur.execute(f"CREATE INDEX IF NOT EXISTS {TABLE}_product_idx ON {TABLE} (product)")
        cur.execute(f"TRUNCATE {TABLE}")
        with cur.copy(f"COPY {TABLE} ({', '.join(COLUMNS)}) FROM STDIN") as copy:
            for row in to_rows(df):
                copy.write_row(row)
    log.info("Loaded %d rows into %s", len(df), TABLE)


# ---------------------------------------------------------------- main


@dataclass
class Stats:
    newest: pd.Timestamp
    start: pd.Timestamp
    in_window: int = 0
    sampled: int = 0


def build_sample(files: list[Path], sample_size: int, seed: int, chunk_size: int) -> tuple[pd.DataFrame, Stats]:
    log.info("Pass 1: finding newest complaint date")
    dates = (c["date_received"] for c in iter_chunks(files, chunk_size, ["date_received"]))
    newest = newest_date(dates)
    stats = Stats(newest=newest, start=window_start(newest))
    log.info("Newest date %s; keeping %s onwards", newest.date(), stats.start.date())

    log.info("Pass 2: cleaning, filtering and sampling")
    kept = None
    for i, raw in enumerate(iter_chunks(files, chunk_size, COLUMNS), start=1):
        chunk = clean_chunk(raw, stats.start)
        stats.in_window += len(chunk)
        kept = update_sample(kept, chunk, sample_size, seed)
        if i % 20 == 0:
            log.info("  %d chunks read, %d rows in window so far", i, stats.in_window)
    sample = finalize_sample(kept)
    stats.sampled = len(sample)
    return sample, stats


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sample-size", type=int, default=DEFAULT_SAMPLE_SIZE)
    p.add_argument("--seed", type=int, default=DEFAULT_SEED)
    p.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    return p.parse_args()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = parse_args()
    load_dotenv(REPO_ROOT / ".env")
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise SystemExit("DATABASE_URL is not set (see .env.example)")

    files = download_snapshot()
    sample, stats = build_sample(files, args.sample_size, args.seed, args.chunk_size)
    log.info(
        "Rows with a narrative since %s: %d; sampled: %d (seed=%d)",
        stats.start.date(), stats.in_window, stats.sampled, args.seed,
    )
    load(sample, database_url)


if __name__ == "__main__":
    main()
