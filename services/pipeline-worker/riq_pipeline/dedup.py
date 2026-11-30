"""De-duplication: is this complaint one we already have?

  * exact duplicate: same customer and a transaction ref in common.
  * possible duplicate: same customer, filed within DEDUP_WINDOW_DAYS, and
    embedding cosine similarity >= DEDUP_SIM_THRESHOLD. 0.81 was tuned on 200
    hand-labelled pairs (eval/dedup/tune_report.md): precision 0.90, recall 0.18.
    It's a careful flag, not a full catch; the analyst decides.

Pure functions over the cases passed in; Session 4 reads earlier cases from Postgres.
"""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from riq_pipeline.config import load_env

DEFAULT_WINDOW_DAYS = 7
DEFAULT_SIM_THRESHOLD = 0.81  # tuned: eval/dedup/tune_report.md


class CaseRef(BaseModel):
    """What dedup needs to know about a case (new or earlier)."""

    case_id: str | None = None
    customer_id: int
    txn_refs: list[str] = Field(default_factory=list)
    created_at: datetime
    embedding: list[float] | None = None


class DuplicateMatch(BaseModel):
    case_id: str
    kind: Literal["exact", "possible"]
    similarity: float | None = None
    shared_txn_refs: list[str] = Field(default_factory=list)


class DedupResult(BaseModel):
    status: Literal["unique", "exact_duplicate", "possible_duplicate"]
    duplicate_of: str | None = None
    matches: list[DuplicateMatch] = Field(default_factory=list)
    provisional: bool = False
    window_days: int
    sim_threshold: float


def settings() -> tuple[int, float]:
    load_env()
    return (int(os.environ.get("DEDUP_WINDOW_DAYS") or DEFAULT_WINDOW_DAYS),
            float(os.environ.get("DEDUP_SIM_THRESHOLD") or DEFAULT_SIM_THRESHOLD))


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        raise ValueError("vectors have different lengths")
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return 0.0 if norm == 0 else sum(x * y for x, y in zip(a, b)) / norm


def find_duplicates(new: CaseRef, earlier: Sequence[CaseRef], window_days: int | None = None,
                    sim_threshold: float | None = None) -> DedupResult:
    default_window, default_threshold = settings()
    window = timedelta(days=default_window if window_days is None else window_days)
    threshold = default_threshold if sim_threshold is None else sim_threshold
    same_customer = [c for c in earlier if c.customer_id == new.customer_id and c.case_id]

    exact = _exact_matches(new, same_customer)
    possible = [] if exact else _possible_matches(new, same_customer, window, threshold)
    matches = exact or possible
    status = "exact_duplicate" if exact else "possible_duplicate" if possible else "unique"
    return DedupResult(status=status, duplicate_of=matches[0].case_id if matches else None,
                       matches=matches, provisional=bool(possible),
                       window_days=window.days, sim_threshold=threshold)


def _exact_matches(new: CaseRef, earlier: list[CaseRef]) -> list[DuplicateMatch]:
    refs = {r.upper() for r in new.txn_refs}
    found = []
    for case in sorted(earlier, key=lambda c: c.created_at):
        shared = sorted(refs & {r.upper() for r in case.txn_refs})
        if shared:
            found.append(DuplicateMatch(case_id=case.case_id, kind="exact", shared_txn_refs=shared))
    return found


def _possible_matches(new: CaseRef, earlier: list[CaseRef], window: timedelta,
                      threshold: float) -> list[DuplicateMatch]:
    if new.embedding is None:
        return []
    found = []
    for case in earlier:
        if case.embedding is None or abs(new.created_at - case.created_at) > window:
            continue
        score = cosine(new.embedding, case.embedding)
        if score >= threshold:
            found.append(DuplicateMatch(case_id=case.case_id, kind="possible", similarity=round(score, 4)))
    return sorted(found, key=lambda m: m.similarity or 0, reverse=True)
