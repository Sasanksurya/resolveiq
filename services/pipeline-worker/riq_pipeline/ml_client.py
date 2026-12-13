"""HTTP client for ml-service (/classify, /embed, /rerank), with timeouts and one typed error.

With ML_BACKEND=onnx, from_env() returns onnx_ml.LocalML instead: the same three
methods, run in this process (the single production container).
"""

from __future__ import annotations

import os

import httpx
from pydantic import BaseModel, ValidationError

from riq_pipeline.config import load_env

DEFAULT_TIMEOUT_S = 10.0


class MLServiceError(Exception):
    """ml-service is down, slow, or answered with something unexpected."""


class ModelScore(BaseModel):
    product: str
    rbi_category: str
    probability: float


class ModelPrediction(BaseModel):
    product: str
    rbi_category: str
    confidence: float
    top: list[ModelScore]
    model_version: str | None = None


class _Embeddings(BaseModel):
    model: str
    dim: int
    vectors: list[list[float]]


class _Rerank(BaseModel):
    model: str
    scores: list[float]


class MLClient:
    def __init__(self, base_url: str, timeout_s: float = DEFAULT_TIMEOUT_S,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)

    @classmethod
    def from_env(cls) -> MLClient:
        load_env()
        backend = os.environ.get("ML_BACKEND", "").strip().lower() or "service"
        if backend == "onnx":
            from riq_pipeline.onnx_ml import LocalML  # late import: onnx_ml imports this module

            return LocalML.from_env()
        if backend != "service":
            raise RuntimeError(f"ML_BACKEND must be 'service' or 'onnx', not {backend!r}")
        url = os.environ.get("ML_SERVICE_URL", "").strip()
        if not url:
            raise RuntimeError("ML_SERVICE_URL is not set (see .env.example)")
        return cls(url, float(os.environ.get("ML_SERVICE_TIMEOUT_S") or DEFAULT_TIMEOUT_S))

    def close(self) -> None:
        self._http.close()

    def classify(self, text: str) -> ModelPrediction:
        return self._post("/classify", {"text": text}, ModelPrediction)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._post("/embed", {"texts": texts}, _Embeddings).vectors

    def rerank(self, query: str, passages: list[str]) -> list[float]:
        """Cross-encoder scores, one per passage, same order (higher = more relevant)."""
        scores = self._post("/rerank", {"query": query, "passages": passages}, _Rerank).scores
        if len(scores) != len(passages):
            raise MLServiceError("ml-service /rerank returned the wrong number of scores")
        return scores

    def _post[M: BaseModel](self, path: str, payload: dict, model: type[M]) -> M:
        try:
            response = self._http.post(path, json=payload)
            response.raise_for_status()
            return model.model_validate_json(response.content)
        except (httpx.HTTPError, ValidationError) as exc:
            raise MLServiceError(f"ml-service POST {path} failed: {exc}") from exc
