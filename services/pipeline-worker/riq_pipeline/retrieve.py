"""Hybrid retrieval of RBI clauses: pgvector + BM25, fused with RRF, reranked by a cross-encoder.

1. Filter: only clauses whose rule fits the case (category_map.yaml rules for the
   RBI category, the claimed mistake's rule, and one Ombudsman scheme).
   The scheme depends on the date the complaint was received: RB-IOS 2021 before
   1 July 2026, RB-IOS 2026 from that day.
   Fee and card cases are narrower still: clause_selection.py names the clause ids
   (by loan sanction date, account type and whether the complaint is overdue), so
   search only orders them.
2. Vector search (pgvector cosine over ml-service /embed vectors) and BM25 over
   the same clauses each produce a ranking.
3. Reciprocal-rank fusion merges them: score = sum(1 / (k + rank)).
4. The cross-encoder (ml-service /rerank) re-scores the fused candidates.

The claimed mistake (from code keyword rules) adds a short English description to
the query, which helps the English-only models with Hinglish complaints. The
scheme's escalation clause is always returned separately, because every reply
must tell the customer how to escalate.

If ml-service is down, it degrades instead of failing: no embedding -> BM25 only;
no reranker -> the fused order. The result says which steps ran.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import numpy as np
import psycopg
import yaml
from psycopg.rows import tuple_row
from pydantic import BaseModel, Field
from rank_bm25 import BM25Okapi

from riq_pipeline import clause_selection, money
from riq_pipeline.classify import CATEGORY_MAP
from riq_pipeline.config import load_env
from riq_pipeline.ml_client import MLClient, MLServiceError
from riq_pipeline.rbi_clauses import Clause, Rule
from riq_pipeline.schemas import MistakeType, VerifiedFacts

RRF_K = 60
DEFAULT_TOP_K = 3
CANDIDATES = 10  # per retriever, before fusion
BANK_RULES: tuple[Rule, ...] = ("TAT_2019", "LIABILITY_2017")
IOS_2026_START = date(2026, 7, 1)
ESCALATION_IDS: dict[Rule, str] = {"IOS_2021": "IOS2021-ESCALATION", "IOS_2026": "IOS2026-ESCALATION"}
ISSUE_QUERY: dict[MistakeType, str] = {
    MistakeType.UPI_FAILED_NO_CREDIT: "UPI account debited but the beneficiary account is not credited",
    MistakeType.ATM_NOT_DISPENSED: "ATM account debited but cash not dispensed",
    MistakeType.CARD_DUPLICATE: "card account debited twice for the same purchase",
    MistakeType.LOAN_UNDISCLOSED_FEE: "loan charge not disclosed in the key fact statement",
    MistakeType.WRONG_MIN_BALANCE_CHARGE: "minimum balance charge levied although balance was maintained",
}
ISSUE_RULES: dict[MistakeType, Rule] = {
    MistakeType.UPI_FAILED_NO_CREDIT: "TAT_2019",
    MistakeType.ATM_NOT_DISPENSED: "TAT_2019",
}
# Mistake types whose clauses come only from these documents (see clause_selection.py)
CASE_RULES: dict[MistakeType, tuple[Rule, ...]] = {
    MistakeType.CARD_DUPLICATE: ("RBC_2025", "CARDS_2025"),
    MistakeType.LOAN_UNDISCLOSED_FEE: ("RBC_2025",),
    MistakeType.WRONG_MIN_BALANCE_CHARGE: ("RBC_2025",),
}


class RetrievedClause(BaseModel):
    id: str
    rule: Rule
    doc_title: str
    para: str
    url: str
    text: str
    verbatim: bool
    score: float  # cross-encoder score, or the RRF score if reranking was skipped
    vector_rank: int | None = None
    bm25_rank: int | None = None


class Retrieval(BaseModel):
    clauses: list[RetrievedClause]
    allowed_rules: list[Rule]
    used_vectors: bool
    reranked: bool
    query: str
    escalation: RetrievedClause | None = None
    notes: list[str] = Field(default_factory=list)

    @property
    def ids(self) -> list[str]:
        """Every clause the draft may cite: the ranked ones plus the escalation clause."""
        return [c.id for c in self.clauses] + ([self.escalation.id] if self.escalation else [])


# ---------- which rules apply ----------


@lru_cache(maxsize=1)
def _category_rules() -> dict[str, frozenset[str]]:
    """RBI category -> rules seen for it anywhere in category_map.yaml."""
    load_env()
    path = Path(os.environ.get("CATEGORY_MAP_PATH") or CATEGORY_MAP)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    entries = list(data.get("any_product_issues", {}).values())
    for product in data["products"].values():
        entries.append(product["default"])
        entries += list((product.get("issues") or {}).values())
    found: dict[str, set[str]] = {}
    for entry in entries:
        if entry.get("category") and entry.get("rule"):
            found.setdefault(entry["category"], set()).add(entry["rule"])
    return {cat: frozenset(rules) for cat, rules in found.items()}


def ombudsman_rule(received_at: datetime) -> Rule:
    """The Ombudsman scheme for a complaint, by its received date in India."""
    return "IOS_2026" if money.txn_date_ist(received_at) >= IOS_2026_START else "IOS_2021"


def allowed_rules(category: str | None, claimed: MistakeType | None, received_at: datetime) -> list[Rule]:
    scheme = ombudsman_rule(received_at)
    if claimed in CASE_RULES:
        return [*CASE_RULES[claimed], scheme]
    if not category or category not in _category_rules():
        return [*BANK_RULES, scheme]
    rules = set(_category_rules()[category])
    if claimed in ISSUE_RULES:
        rules.add(ISSUE_RULES[claimed])
    return [*(r for r in BANK_RULES if r in rules), scheme]


# ---------- storage ----------


class ChunkStore(Protocol):
    def clauses(self, rules: Sequence[Rule]) -> list[Clause]: ...

    def nearest(self, vector: Sequence[float], rules: Sequence[Rule], limit: int) -> list[str]: ...


class PgChunkStore:
    """riq.rbi_chunks in Postgres (built by index_rbi). Works with any connection row factory."""

    def __init__(self, conn: psycopg.Connection) -> None:
        from pgvector.psycopg import register_vector

        register_vector(conn)
        self.conn = conn

    def clauses(self, rules: Sequence[Rule]) -> list[Clause]:
        rows = self.conn.cursor(row_factory=tuple_row).execute(
            "SELECT id, rule, doc_title, para, url, text, verbatim FROM riq.rbi_chunks "
            "WHERE rule = ANY(%s) ORDER BY id", (list(rules),)).fetchall()
        return [Clause(id=r[0], rule=r[1], doc_title=r[2], para=r[3], url=r[4], text=r[5], verbatim=r[6])
                for r in rows]

    def nearest(self, vector: Sequence[float], rules: Sequence[Rule], limit: int) -> list[str]:
        rows = self.conn.cursor(row_factory=tuple_row).execute(
            "SELECT id FROM riq.rbi_chunks WHERE rule = ANY(%s) ORDER BY embedding <=> %s LIMIT %s",
            (list(rules), np.asarray(vector, dtype=np.float32), limit)).fetchall()
        return [r[0] for r in rows]


# ---------- ranking ----------


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def bm25_ranking(query: str, clauses: Sequence[Clause], limit: int) -> list[str]:
    if not clauses:
        return []
    bm25 = BM25Okapi([tokenize(c.search_text()) for c in clauses])
    scores = bm25.get_scores(tokenize(query))
    order = sorted(range(len(clauses)), key=lambda i: (-scores[i], clauses[i].id))
    return [clauses[i].id for i in order[:limit] if scores[i] > 0]


def rrf(rankings: Sequence[Sequence[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    """Reciprocal-rank fusion. Ties break on id so the order is deterministic."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, cid in enumerate(ranking, start=1):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def build_query(text: str, claimed: MistakeType | None) -> str:
    return f"{text}\nIssue: {ISSUE_QUERY[claimed]}" if claimed in ISSUE_QUERY else text


def retrieve(text: str, category: str | None, claimed: MistakeType | None, store: ChunkStore,
             ml: MLClient, received_at: datetime, top_k: int | None = None,
             facts: VerifiedFacts | None = None) -> Retrieval:
    load_env()
    top_k = top_k or int(os.environ.get("RETRIEVE_TOP_K") or DEFAULT_TOP_K)
    query = build_query(text, claimed)
    rules = allowed_rules(category, claimed, received_at)
    escalation_id = ESCALATION_IDS[ombudsman_rule(received_at)]
    clauses = {c.id: c for c in store.clauses(rules)}
    notes: list[str] = []
    limit = CANDIDATES
    selected = _selected_ids(claimed, facts, received_at)
    if selected is not None:
        notes += [f"{cid} is not in the index: run index_rbi" for cid in selected if cid not in clauses]
        limit = max(len(clauses), 1)  # rank everything, so no selected clause is cut off
        clauses = {cid: c for cid, c in clauses.items() if cid in (*selected, escalation_id)}

    vector_ids: list[str] = []
    try:
        vector_ids = store.nearest(ml.embed([query])[0], rules, limit)
    except MLServiceError as exc:
        notes.append(f"vector search skipped: {exc}")
    bm25_ids = bm25_ranking(query, list(clauses.values()), CANDIDATES)
    fused = [(cid, s) for cid, s in rrf([vector_ids, bm25_ids]) if cid in clauses]
    found = {cid for cid, _ in fused}
    fused += [(cid, 0.0) for cid in selected or () if cid in clauses and cid not in found]

    scored, reranked = fused, False
    if fused:
        try:
            ce = ml.rerank(query, [clauses[cid].search_text() for cid, _ in fused])
            scored = sorted(zip([cid for cid, _ in fused], ce), key=lambda p: (-p[1], p[0]))
            reranked = True
        except MLServiceError as exc:
            notes.append(f"reranking skipped: {exc}")

    def to_out(cid: str, score: float) -> RetrievedClause:
        return RetrievedClause(**clauses[cid].model_dump(), score=round(float(score), 4),
                               vector_rank=_rank(vector_ids, cid), bm25_rank=_rank(bm25_ids, cid))

    ranked = [(cid, score) for cid, score in scored if cid != escalation_id]
    escalation = next((to_out(cid, sc) for cid, sc in scored if cid == escalation_id), None)
    if escalation is None and escalation_id in clauses:
        escalation = to_out(escalation_id, 0.0)
    return Retrieval(clauses=[to_out(cid, sc) for cid, sc in ranked[:top_k]], allowed_rules=rules,
                     used_vectors=bool(vector_ids), reranked=reranked, query=query,
                     escalation=escalation, notes=notes)


def _selected_ids(claimed: MistakeType | None, facts: VerifiedFacts | None,
                  received_at: datetime) -> tuple[str, ...] | None:
    if facts is None:
        return clause_selection.clause_ids(claimed)
    overdue = money.resolution_overdue(money.txn_date_ist(received_at), facts.as_of_date)
    return clause_selection.clause_ids(
        claimed, loan_type=facts.loan_type, loan_sanctioned_on=facts.loan_sanctioned_on,
        account_type=facts.account_type, resolution_overdue=overdue)


def _rank(ranking: list[str], cid: str) -> int | None:
    return ranking.index(cid) + 1 if cid in ranking else None
