"""ml-service API: fast tests with fake models, plus one test against the real registered model."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient
from ml_service.api import MAX_EMBED_BATCH, LoadedClassifier, create_app
from ml_service.tracking import ARTIFACTS


@pytest.fixture(autouse=True)
def no_preload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ML_PRELOAD", "0")  # tests load only the models they use


UPI_TEXT = ("On 20 Nov 2026 I paid Rs 12,000 by UPI. The money was debited from my account "
            "but the merchant says it never arrived and it is still not refunded.")


class FakeProba:
    classes_ = np.array(["Credit card", "Money transfer, virtual currency, or money service", "Mortgage"])

    def predict_proba(self, texts):
        return np.array([[0.1, 0.7, 0.2] for _ in texts])


class FakeEmbedder:
    model_name = "fake-mini"

    def encode(self, texts):
        return np.array([[1.0, 0.0, float(len(t))] for t in texts], dtype=np.float32)


@pytest.fixture
def client():
    app = create_app(LoadedClassifier(FakeProba(), "models:/fake/1", "1"), FakeEmbedder())
    with TestClient(app) as c:
        yield c


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok", "classifier": "models:/fake/1",
                                            "model_version": "1"}


def test_classify_returns_top_product_rbi_category_and_confidence(client: TestClient) -> None:
    body = client.post("/classify", json={"text": UPI_TEXT}).json()
    assert body["product"] == "Money transfer, virtual currency, or money service"
    assert body["rbi_category"] == "DIGITAL_BANKING"
    assert body["confidence"] == 0.7
    assert [t["product"] for t in body["top"]] == [
        "Money transfer, virtual currency, or money service", "Mortgage", "Credit card"]
    assert body["top"][1]["rbi_category"] == "LOANS_AND_ADVANCES"


@pytest.mark.parametrize("payload", [{"text": ""}, {"text": "   "}, {}, {"text": "x" * 20_001}])
def test_classify_rejects_bad_input(client: TestClient, payload: dict) -> None:
    assert client.post("/classify", json=payload).status_code == 422


def test_embed_returns_one_vector_per_text(client: TestClient) -> None:
    body = client.post("/embed", json={"texts": ["a", "bbb"]}).json()
    assert body["model"] == "fake-mini" and body["dim"] == 3
    assert body["vectors"] == [[1.0, 0.0, 1.0], [1.0, 0.0, 3.0]]


@pytest.mark.parametrize("texts", [[], ["x"] * (MAX_EMBED_BATCH + 1)])
def test_embed_rejects_empty_or_oversized_batches(client: TestClient, texts: list) -> None:
    assert client.post("/embed", json={"texts": texts}).status_code == 422


@pytest.mark.skipif(not (ARTIFACTS / "mlflow.db").exists(), reason="no local MLflow registry")
def test_real_registered_model_loads_and_scores() -> None:
    with TestClient(create_app(embedder=FakeEmbedder())) as c:
        health = c.get("/health").json()
        body = c.post("/classify", json={"text": UPI_TEXT}).json()
    assert health["model_version"] is not None
    assert 0.0 < body["confidence"] <= 1.0
    assert abs(sum(t["probability"] for t in body["top"]) - 1.0) < 0.5  # top 3 of 11 classes
    assert body["rbi_category"] in {"DIGITAL_BANKING", "DEPOSIT_ACCOUNTS", "CREDIT_CARD",
                                    "LOANS_AND_ADVANCES", "CHARGES", "CREDIT_INFORMATION",
                                    "ATM_DEBIT_CARD", "FAIR_PRACTICES_CODE", "UNAUTHORISED_TXN",
                                    "REMITTANCES", "UNMAPPED"}


class FakeReranker:
    model_name = "fake-ce"

    def score(self, query, passages):
        return [float(sum(w in p for w in query.split())) for p in passages]


def test_rerank_scores_each_passage_in_order() -> None:
    app = create_app(LoadedClassifier(FakeProba(), "models:/fake/1", "1"), FakeEmbedder(), FakeReranker())
    with TestClient(app) as c:
        body = c.post("/rerank", json={"query": "upi failed", "passages": ["atm cash", "upi failed debit"]}).json()
        assert c.post("/rerank", json={"query": "q", "passages": []}).status_code == 422
    assert body == {"model": "fake-ce", "scores": [0.0, 2.0]}


def test_real_cross_encoder_ranks_the_relevant_passage_first() -> None:
    from ml_service.api import LazyReranker

    scores = LazyReranker().score("UPI payment debited but beneficiary not credited",
                                  ["ATM cash not dispensed, reverse within T+5 days",
                                   "UPI: account debited but the beneficiary account is not credited"])
    assert scores[1] > scores[0]


def test_metrics_count_requests_by_route_and_predictions_by_category(client: TestClient) -> None:
    client.post("/classify", json={"text": UPI_TEXT})
    client.post("/classify", json={"text": ""})
    text = client.get("/metrics").text
    assert 'riq_http_requests_total{service="ml-service",method="POST",route="/classify",status="200"}' in text
    assert 'route="/classify",status="422"}' in text
    assert 'riq_ml_predictions_total{rbi_category="DIGITAL_BANKING"}' in text
    assert 'riq_http_request_duration_seconds_bucket{service="ml-service",method="POST",route="/classify",le="+Inf"}' in text
