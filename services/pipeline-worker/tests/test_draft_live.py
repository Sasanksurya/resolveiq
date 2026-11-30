"""Live: the test UPI complaint end to end through Verify, retrieval and ONE real Groq draft.

Skipped unless RUN_LIVE_LLM=1. Needs docker compose (db, mock-bank) and ml-service on :8002.
"""

from __future__ import annotations

import os
from decimal import Decimal

import httpx
import pytest
from riq_pipeline.bank_client import BankClient
from riq_pipeline.draft import draft_reply
from riq_pipeline.index_rbi import connect
from riq_pipeline.llm import LLMChain
from riq_pipeline.ml_client import MLClient
from riq_pipeline.redact import redact
from riq_pipeline.retrieve import PgChunkStore, retrieve
from riq_pipeline.schemas import MistakeType
from riq_pipeline.verify import verify

from tests.fixtures import complaint

pytestmark = [pytest.mark.live, pytest.mark.skipif(os.environ.get("RUN_LIVE_LLM") != "1",
                                                   reason="set RUN_LIVE_LLM=1 to spend one Groq call")]


def test_live_draft_cites_tat_2019_with_exact_amounts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIFY_AS_OF_DATE", "2026-11-28")
    ml_url = os.environ.get("ML_SERVICE_URL") or "http://127.0.0.1:8002"
    bank_url = os.environ.get("MOCK_BANK_URL") or "http://127.0.0.1:8001"
    for url in (ml_url, bank_url):
        try:
            httpx.get(f"{url}/health", timeout=3).raise_for_status()
        except httpx.HTTPError:
            pytest.skip(f"{url} not running")

    text = redact(complaint("upi_test_customer")["text"]).text
    with BankClient(bank_url) as bank:
        facts = verify(bank, 201, "UPI684866618892")
    ml = MLClient(ml_url, timeout_s=30)
    with connect() as conn:
        found = retrieve(text, "DIGITAL_BANKING", MistakeType.UPI_FAILED_NO_CREDIT, PgChunkStore(conn), ml)
    result = draft_reply(facts, found, text, LLMChain.from_env())
    print("\n" + result.model_dump_json(indent=2))

    assert result.status == "drafted", result.reasons + result.guardrail_errors
    assert "TAT2019-UPI-4A" in result.draft.citations
    assert result.facts.refund == Decimal("12000.00") and result.facts.compensation == Decimal("700.00")
    assert "12,000.00" in result.draft.body and "700.00" in result.draft.body
