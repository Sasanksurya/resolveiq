"""Load and validate config/rbi_clauses.yaml (the RBI text ResolveIQ can cite)."""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, field_validator

from riq_pipeline.config import load_env

CLAUSES_PATH = Path(__file__).resolve().parents[3] / "config" / "rbi_clauses.yaml"
Rule = Literal["TAT_2019", "LIABILITY_2017", "IOS_2021", "IOS_2026", "RBC_2025", "CARDS_2025"]


class Clause(BaseModel):
    id: str
    rule: Rule
    doc_title: str
    para: str
    url: str
    text: str
    verbatim: bool

    @field_validator("text")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return " ".join(value.split())

    def search_text(self) -> str:
        """What gets embedded and BM25-indexed: title + location + text."""
        return f"{self.doc_title}. {self.para}. {self.text}"

    def content_hash(self) -> str:
        return hashlib.sha256(self.search_text().encode("utf-8")).hexdigest()


def clauses_path() -> Path:
    load_env()
    return Path(os.environ.get("RBI_CLAUSES_PATH") or CLAUSES_PATH)


@lru_cache(maxsize=4)
def load_clauses(path: Path | None = None) -> tuple[Clause, ...]:
    raw = yaml.safe_load((path or clauses_path()).read_text(encoding="utf-8"))
    docs = raw["documents"]
    clauses = tuple(Clause(doc_title=docs[c["rule"]]["title"], url=docs[c["rule"]]["url"], **c)
                    for c in raw["clauses"])
    ids = [c.id for c in clauses]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate clause ids in rbi_clauses.yaml")
    return clauses
