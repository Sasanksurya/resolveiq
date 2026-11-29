"""Live check: the test UPI complaint through the real ml-service and ONE real Groq call.

Skipped unless RUN_LIVE_LLM=1, so normal test runs never spend Groq quota.
Needs ml-service running:  cd services/ml-service && uv run uvicorn ml_service.api:app --port 8002
"""

from __future__ import annotations

import os

import httpx
import pytest
from riq_pipeline.classify import classify
from riq_pipeline.config import load_env
from riq_pipeline.llm import GroqLLM
from riq_pipeline.ml_client import MLClient
from riq_pipeline.redact import redact
from riq_pipeline.schemas import MistakeType

from tests.fixtures import complaint

pytestmark = [pytest.mark.live, pytest.mark.skipif(os.environ.get("RUN_LIVE_LLM") != "1",
                                                   reason="set RUN_LIVE_LLM=1 to spend one Groq call")]


def test_test_upi_complaint_is_digital_banking_live() -> None:
    load_env()
    url = os.environ.get("ML_SERVICE_URL") or "http://127.0.0.1:8002"
    try:
        httpx.get(f"{url}/health", timeout=5).raise_for_status()
    except httpx.HTTPError as exc:
        pytest.skip(f"ml-service not running at {url}: {exc}")

    redacted = redact(complaint("upi_test_customer")["text"])
    result = classify(redacted.text, MLClient(url), GroqLLM.from_env())
    print("\n" + result.model_dump_json(indent=2))
    assert result.rbi_category == "DIGITAL_BANKING"
    assert result.claimed_issue is MistakeType.UPI_FAILED_NO_CREDIT
    assert not result.needs_human
