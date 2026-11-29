"""Load complaints from Postgres, clean labels, de-duplicate and split."""

from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import psycopg
from dotenv import load_dotenv
from sklearn.model_selection import train_test_split

from ml_service.labels import REPO_ROOT, normalise_product, rbi_category

log = logging.getLogger(__name__)

SEED = 42
VAL_SIZE = 0.15
TEST_SIZE = 0.15
SERVICE_ROOT = Path(__file__).resolve().parents[1]
SPLITS_DIR = SERVICE_ROOT / "artifacts" / "splits"

QUERY = """
SELECT complaint_id, product, sub_product, consumer_complaint_narrative AS text
FROM cfpb_complaints
ORDER BY complaint_id
"""


def database_url() -> str:
    load_dotenv(REPO_ROOT / ".env")
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set (see .env.example)")
    return url


def load_raw(url: str) -> pd.DataFrame:
    with psycopg.connect(url) as conn, conn.cursor() as cur:
        cur.execute(QUERY)
        cols = [d.name for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)


def add_labels(df: pd.DataFrame) -> pd.DataFrame:
    """Add `label` (normalised product) and `rbi` (RBI category) columns."""
    out = df.copy()
    out["label"] = [normalise_product(p, s) for p, s in zip(out["product"], out["sub_product"])]
    out["rbi"] = out["label"].map(rbi_category)
    return out


def text_key(text: str) -> str:
    """Hash of the narrative with whitespace collapsed, used to find duplicates."""
    return hashlib.sha1(" ".join(text.split()).encode("utf-8")).hexdigest()


def deduplicate(df: pd.DataFrame) -> pd.DataFrame:
    """Keep one row per distinct narrative.

    About a quarter of narratives are exact copies (form letters sent many
    times). Left in, the same text could sit in train and test and inflate
    scores. Each kept row gets the group's most common label; ties go to the
    row with the lowest complaint_id.
    """
    out = df.assign(key=df["text"].map(text_key))
    counts = out.groupby(["key", "label"]).size().rename("n").reset_index()
    first_id = out.groupby(["key", "label"])["complaint_id"].min().rename("first_id")
    counts = counts.join(first_id, on=["key", "label"])
    best = counts.sort_values(["key", "n", "first_id"], ascending=[True, False, True])
    best = best.drop_duplicates("key")
    kept = out.merge(best[["key", "first_id"]], left_on=["key", "complaint_id"], right_on=["key", "first_id"])
    return kept.drop(columns=["key", "first_id"]).sort_values("complaint_id").reset_index(drop=True)


@dataclass(frozen=True)
class Split:
    train: pd.DataFrame
    val: pd.DataFrame
    test: pd.DataFrame


def split(df: pd.DataFrame, seed: int = SEED) -> Split:
    """Stratified 70/15/15 split on `label` with a fixed seed."""
    # Exact row counts, not fractions: 0.15 / 0.85 has float error that can add a row.
    n_test, n_val = round(len(df) * TEST_SIZE), round(len(df) * VAL_SIZE)
    train_val, test = train_test_split(df, test_size=n_test, stratify=df["label"], random_state=seed)
    train, val = train_test_split(train_val, test_size=n_val, stratify=train_val["label"], random_state=seed)
    return Split(*(part.reset_index(drop=True) for part in (train, val, test)))


def save_split_ids(parts: Split, directory: Path = SPLITS_DIR) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("train", "val", "test"):
        ids = getattr(parts, name)["complaint_id"].sort_values()
        (directory / f"{name}_ids.txt").write_text("\n".join(map(str, ids)) + "\n")


def load_split() -> Split:
    """Full pipeline: load, label, de-duplicate, split, record the IDs."""
    raw = load_raw(database_url())
    labelled = add_labels(raw)
    unique = deduplicate(labelled)
    log.info("Loaded %d rows, %d after removing duplicate narratives", len(raw), len(unique))
    parts = split(unique)
    save_split_ids(parts)
    log.info("Split sizes: train=%d val=%d test=%d", len(parts.train), len(parts.val), len(parts.test))
    return parts
