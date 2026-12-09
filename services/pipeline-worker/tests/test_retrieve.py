"""Retrieval: rule filter, BM25, RRF, rerank and degraded modes (fakes), plus the live index."""

from __future__ import annotations

import os
from datetime import datetime

import httpx
import pytest
from riq_pipeline.ml_client import MLClient, MLServiceError
from riq_pipeline.rbi_clauses import Clause, load_clauses
from riq_pipeline.redact import redact
from riq_pipeline.retrieve import (
    ESCALATION_IDS,
    allowed_rules,
    bm25_ranking,
    build_query,
    ombudsman_rule,
    retrieve,
    rrf,
)
from riq_pipeline.schemas import MistakeType as M

from tests.fixtures import complaint


class FakeStore:
    """In-memory store; `nearest` returns a fixed order (stands in for pgvector)."""

    def __init__(self, clauses: tuple[Clause, ...], nearest_order: list[str]) -> None:
        self._clauses, self._order = clauses, nearest_order

    def clauses(self, rules):
        return [c for c in self._clauses if c.rule in rules]

    def nearest(self, vector, rules, limit):
        keep = {c.id for c in self.clauses(rules)}
        return [cid for cid in self._order if cid in keep][:limit]


class FakeML:
    def __init__(self, embed_ok: bool = True, rerank_ok: bool = True, favourite: str | None = None) -> None:
        self.embed_ok, self.rerank_ok, self.favourite = embed_ok, rerank_ok, favourite
        self.rerank_queries: list[str] = []

    def embed(self, texts):
        if not self.embed_ok:
            raise MLServiceError("down")
        return [[0.0] * 384 for _ in texts]

    def rerank(self, query, passages):
        if not self.rerank_ok:
            raise MLServiceError("down")
        self.rerank_queries.append(query)
        return [5.0 if self.favourite and self.favourite in p else 0.0 for p in passages]


CLAUSES = load_clauses()
BEFORE = datetime.fromisoformat("2026-06-30T23:59:00+05:30")  # last minute of RB-IOS 2021
AFTER = datetime.fromisoformat("2026-07-01T00:00:00+05:30")   # first minute of RB-IOS 2026
NOW = datetime.fromisoformat("2026-11-28T10:00:00+05:30")


def test_allowed_rules_follow_the_category_map() -> None:
    assert allowed_rules("DIGITAL_BANKING", M.UPI_FAILED_NO_CREDIT, NOW) == ["TAT_2019", "IOS_2026"]
    assert allowed_rules("UNAUTHORISED_TXN", None, NOW) == ["LIABILITY_2017", "IOS_2026"]
    assert allowed_rules("DEPOSIT_ACCOUNTS", None, NOW) == ["IOS_2026"]
    # the claimed issue adds its rule even when the category alone would not
    assert "TAT_2019" in allowed_rules("DEPOSIT_ACCOUNTS", M.ATM_NOT_DISPENSED, NOW)
    assert allowed_rules(None, None, NOW) == ["TAT_2019", "LIABILITY_2017", "IOS_2026"]


def test_rrf_fuses_and_breaks_ties_by_id() -> None:
    fused = rrf([["a", "b", "c"], ["b", "a"]], k=60)
    assert [cid for cid, _ in fused] == ["a", "b", "c"]  # a and b tie on score; a < b
    assert fused[0][1] == pytest.approx(1 / 61 + 1 / 62)


def test_bm25_finds_the_upi_row_by_words() -> None:
    tat = [c for c in CLAUSES if c.rule == "TAT_2019"]
    assert bm25_ranking("UPI beneficiary account not credited", tat, 3)[0] == "TAT2019-UPI-4A"


def test_query_gets_an_english_issue_description() -> None:
    assert build_query("paise nahi mile", M.UPI_FAILED_NO_CREDIT).endswith(
        "UPI account debited but the beneficiary account is not credited")
    assert build_query("rude staff", None) == "rude staff"


def test_reranker_decides_the_order_and_escalation_is_always_attached() -> None:
    ml = FakeML(favourite="cash not dispensed")
    r = retrieve("my money", "ATM_DEBIT_CARD", M.ATM_NOT_DISPENSED,
                 FakeStore(CLAUSES, ["TAT2019-UPI-4A", "TAT2019-ATM-1A"]), ml, NOW, top_k=2)  # type: ignore[arg-type]
    assert r.clauses[0].id == "TAT2019-ATM-1A" and r.reranked and r.used_vectors
    escalation_id = ESCALATION_IDS["IOS_2026"]
    assert r.escalation and r.escalation.id == escalation_id and escalation_id not in [c.id for c in r.clauses]
    assert r.ids[-1] == escalation_id
    assert all(c.rule in ("TAT_2019", "LIABILITY_2017", "IOS_2026") for c in r.clauses)
    assert "cash not dispensed" in ml.rerank_queries[0]


def test_filter_never_returns_a_clause_from_another_rule() -> None:
    r = retrieve("someone used my card without permission", "UNAUTHORISED_TXN", None,
                 FakeStore(CLAUSES, [c.id for c in CLAUSES]), FakeML(), NOW, top_k=5)  # type: ignore[arg-type]
    assert {c.rule for c in r.clauses} <= {"LIABILITY_2017", "IOS_2026"}


def test_ml_service_down_degrades_to_bm25_and_rrf_order() -> None:
    r = retrieve("UPI beneficiary not credited", "DIGITAL_BANKING", M.UPI_FAILED_NO_CREDIT,
                 FakeStore(CLAUSES, []), FakeML(embed_ok=False, rerank_ok=False), NOW)  # type: ignore[arg-type]
    assert not r.used_vectors and not r.reranked and len(r.notes) == 2
    assert r.clauses[0].id == "TAT2019-UPI-4A"


@pytest.mark.parametrize(("received", "rule", "other"), [
    (BEFORE, "IOS_2021", "IOS_2026"),
    (AFTER, "IOS_2026", "IOS_2021"),
])
def test_ombudsman_scheme_follows_the_complaint_received_date(received, rule, other) -> None:
    r = retrieve("please help with my account", "DEPOSIT_ACCOUNTS", None,
                 FakeStore(CLAUSES, [c.id for c in CLAUSES]), FakeML(), received, top_k=5)  # type: ignore[arg-type]
    assert r.escalation and r.escalation.id == ESCALATION_IDS[rule]
    assert r.allowed_rules == [rule] and other not in {c.rule for c in [*r.clauses, r.escalation]}


def test_the_received_date_is_read_in_indian_time() -> None:
    assert ombudsman_rule(datetime.fromisoformat("2026-06-30T18:29:00+00:00")) == "IOS_2021"  # 23:59 IST
    assert ombudsman_rule(datetime.fromisoformat("2026-06-30T18:30:00+00:00")) == "IOS_2026"  # 00:00 IST, 1 July


# ---------- integration: real index (pgvector) + real ml-service ----------


def _live_ml() -> MLClient:
    url = os.environ.get("ML_SERVICE_URL") or "http://127.0.0.1:8002"
    try:
        httpx.get(f"{url}/health", timeout=3).raise_for_status()
    except httpx.HTTPError:
        pytest.skip(f"ml-service not running at {url}")
    return MLClient(url, timeout_s=30)


@pytest.mark.integration
@pytest.mark.parametrize(("cid", "category", "issue", "expected"), [
    ("upi_test_customer", "DIGITAL_BANKING", M.UPI_FAILED_NO_CREDIT, "TAT2019-UPI-4A"),
    ("atm_not_dispensed", "ATM_DEBIT_CARD", M.ATM_NOT_DISPENSED, "TAT2019-ATM-1A"),
    ("upi_hinglish", "DIGITAL_BANKING", M.UPI_FAILED_NO_CREDIT, "TAT2019-UPI-4A"),
])
def test_live_retrieval_puts_the_right_tat_row_first(cid, category, issue, expected) -> None:
    from riq_pipeline.index_rbi import connect, index
    from riq_pipeline.retrieve import PgChunkStore

    ml = _live_ml()
    with connect() as conn:
        stats = index(conn, ml, CLAUSES)  # no-op when already indexed
        assert stats["clauses"] == len(CLAUSES)
        r = retrieve(redact(complaint(cid)["text"]).text, category, issue, PgChunkStore(conn), ml, NOW)
    assert r.used_vectors and r.reranked
    assert r.clauses[0].id == expected, [(c.id, c.score) for c in r.clauses]
