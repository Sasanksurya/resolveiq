"""MLClient against a mocked ml-service (respx)."""

import httpx
import pytest
import respx

from riq_pipeline.ml_client import MLClient, MLServiceError

BASE = "http://ml.test"


@respx.mock
def test_classify_and_embed() -> None:
    respx.post(f"{BASE}/classify").respond(json={
        "product": "Mortgage", "rbi_category": "LOANS_AND_ADVANCES", "confidence": 0.8,
        "top": [{"product": "Mortgage", "rbi_category": "LOANS_AND_ADVANCES", "probability": 0.8}],
        "model_uri": "models:/x/2", "model_version": "2"})
    respx.post(f"{BASE}/embed").respond(json={"model": "m", "dim": 2, "vectors": [[0.1, 0.2]]})
    client = MLClient(BASE)
    assert client.classify("text").rbi_category == "LOANS_AND_ADVANCES"
    assert client.embed(["text"]) == [[0.1, 0.2]]


@respx.mock
@pytest.mark.parametrize("mock", [
    {"side_effect": httpx.ConnectError("refused")},
    {"side_effect": httpx.ReadTimeout("slow")},
    {"return_value": httpx.Response(500)},
    {"return_value": httpx.Response(200, json={"unexpected": True})},
])
def test_failures_become_ml_service_error(mock: dict) -> None:
    respx.post(f"{BASE}/classify").mock(**mock)
    with pytest.raises(MLServiceError):
        MLClient(BASE).classify("text")
