"""ml-service HTTP API: classify complaint text and embed text for de-duplication.

POST /classify  -> CFPB product, RBI category and a confidence from predict_proba
POST /embed     -> MiniLM sentence vectors (normalised, so dot product = cosine)
POST /rerank    -> cross-encoder relevance scores for (query, passage) pairs
GET  /health, GET /metrics (Prometheus)

The classifier is the registered MLflow model (TF-IDF + logistic regression from
Stage 3), loaded once at startup. MiniLM and the cross-encoder are loaded at startup
(set ML_PRELOAD=0 to load them on first use instead).

Run locally:  uv run uvicorn ml_service.api:app --port 8002
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ml_service.labels import rbi_category
from ml_service.logjson import reset_correlation_id, set_correlation_id, setup_logging
from ml_service.metrics import CONTENT_TYPE, REGISTRY, counter, histogram

log = logging.getLogger(__name__)

DEFAULT_MODEL_URI = "models:/resolveiq-complaint-classifier/latest"
MAX_TEXT_CHARS = 20_000
MAX_EMBED_BATCH = 64
MAX_RERANK_PASSAGES = 50
DEFAULT_RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
TOP_K = 3


# ---------- the two models behind the API ----------


class ProbaModel(Protocol):
    classes_: Sequence[str]

    def predict_proba(self, texts: list[str]): ...


class Embedder(Protocol):
    model_name: str

    def encode(self, texts: Sequence[str]): ...


@dataclass
class LoadedClassifier:
    model: ProbaModel
    uri: str
    version: str | None = None


def load_classifier(uri: str | None = None) -> LoadedClassifier:
    """Load the registered pyfunc and unwrap the sklearn pipeline (pyfunc has no predict_proba)."""
    import mlflow
    import mlflow.pyfunc

    from ml_service.tracking import TRACKING_URI

    uri = uri or os.environ.get("CLASSIFIER_MODEL_URI") or DEFAULT_MODEL_URI
    mlflow.set_tracking_uri(TRACKING_URI)
    pyfunc = mlflow.pyfunc.load_model(uri)
    wrapper = pyfunc.unwrap_python_model()
    if getattr(wrapper, "kind", None) != "tfidf_logreg":
        raise RuntimeError(f"{uri} is not the TF-IDF model; /classify needs predict_proba on raw text")
    # A plain folder path (as in Docker) has no registry; CLASSIFIER_MODEL_VERSION labels it.
    version = (os.environ.get("CLASSIFIER_MODEL_VERSION") or getattr(pyfunc.metadata, "model_version", None)
               or (_registry_version(uri) if uri.startswith("models:/") else None))
    log.info("Loaded classifier %s (version %s)", uri, version)
    return LoadedClassifier(model=wrapper.model, uri=uri, version=str(version) if version else None)


def _registry_version(uri: str) -> str | None:
    import mlflow

    name, _, ref = uri.removeprefix("models:/").partition("/")
    if not name or ref != "latest":
        return ref or None
    versions = mlflow.MlflowClient().search_model_versions(f"name='{name}'")
    return max((v.version for v in versions), key=int, default=None)


class LazyEmbedder:
    """MiniLM, loaded on first use (thread-safe: FastAPI runs sync endpoints in a pool)."""

    def __init__(self) -> None:
        from ml_service.models import EMBED_MODEL

        self.model_name = EMBED_MODEL
        self._encoder = None
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:  # the model itself loads under the lock, so two first calls load it once
            if self._encoder is None:
                from ml_service.models import Encoder

                encoder = Encoder(self.model_name)
                _ = encoder.model
                self._encoder = encoder

    def encode(self, texts: Sequence[str]):
        self.load()
        return self._encoder.encode(list(texts))  # no cache name: nothing is written to disk


class Reranker(Protocol):
    model_name: str

    def score(self, query: str, passages: Sequence[str]) -> list[float]: ...


class LazyReranker:
    """Cross-encoder, loaded on first /rerank call. Shares the process (and torch) with MiniLM."""

    def __init__(self, model_name: str | None = None) -> None:
        self.model_name = model_name or os.environ.get("RERANK_MODEL") or DEFAULT_RERANK_MODEL
        self._model = None
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:
            if self._model is None:
                from sentence_transformers import CrossEncoder

                log.info("Loading reranker %s", self.model_name)
                model = CrossEncoder(self.model_name, device="cpu")
                model.predict([("warm", "up")])  # first predict is slow; pay it at load time
                self._model = model

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        self.load()
        return [float(s) for s in self._model.predict([(query, p) for p in passages])]


# ---------- request / response models ----------


class ClassifyRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)


class ProductScore(BaseModel):
    product: str
    rbi_category: str
    probability: float


class ClassifyResponse(BaseModel):
    product: str
    rbi_category: str
    confidence: float
    top: list[ProductScore]
    model_uri: str
    model_version: str | None


class EmbedRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=MAX_EMBED_BATCH)


class EmbedResponse(BaseModel):
    model: str
    dim: int
    vectors: list[list[float]]


class RerankRequest(BaseModel):
    query: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    passages: list[str] = Field(min_length=1, max_length=MAX_RERANK_PASSAGES)


class RerankResponse(BaseModel):
    model: str
    scores: list[float]  # one per passage, same order; higher = more relevant


class Health(BaseModel):
    status: str
    classifier: str
    model_version: str | None


# ---------- metrics ----------

REQUESTS = counter("riq_http_requests_total", "HTTP requests by route and status code",
                   ["service", "method", "route", "status"])
LATENCY = histogram("riq_http_request_duration_seconds", "HTTP request latency", ["service", "method", "route"])
PREDICTIONS = counter("riq_ml_predictions_total", "Classifier predictions by RBI category", ["rbi_category"])
ITEMS = counter("riq_ml_items_total", "Texts embedded / passages reranked", ["op"])


def instrument(app: FastAPI, service: str = "ml-service") -> None:
    @app.middleware("http")
    async def observe(request: Request, call_next):
        token = set_correlation_id(request.headers.get("x-correlation-id", "")[:64] or None)
        started, status = time.perf_counter(), 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            LATENCY.observe(time.perf_counter() - started, service=service, method=request.method, route=route)
            REQUESTS.inc(service=service, method=request.method, route=route, status=str(status))
            reset_correlation_id(token)

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(REGISTRY.render(), media_type=CONTENT_TYPE)


# ---------- app ----------


def create_app(classifier: LoadedClassifier | None = None, embedder: Embedder | None = None,
               reranker: Reranker | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.classifier = classifier or load_classifier()
        app.state.embedder = embedder or LazyEmbedder()
        app.state.reranker = reranker or LazyReranker()
        if os.environ.get("ML_PRELOAD", "1") != "0":
            # Every pipeline run embeds and reranks, so load both now rather than
            # making the first complaint wait (cold start is longer than a 10 s client timeout).
            for model in (app.state.embedder, app.state.reranker):
                if hasattr(model, "load"):
                    model.load()
        yield

    app = FastAPI(title="ResolveIQ ml-service", version="0.1.0", lifespan=lifespan,
                  description="Complaint classifier, text embeddings and reranking. No customer data is stored.")
    instrument(app)

    @app.get("/health", response_model=Health)
    def health(request: Request) -> Health:
        clf: LoadedClassifier = request.app.state.classifier
        return Health(status="ok", classifier=clf.uri, model_version=clf.version)

    @app.post("/classify", response_model=ClassifyResponse)
    def classify(body: ClassifyRequest, request: Request) -> ClassifyResponse:
        clf: LoadedClassifier = request.app.state.classifier
        if not body.text.strip():
            raise HTTPException(status_code=422, detail="text is blank")
        probs = clf.model.predict_proba([body.text])[0]
        ranked = sorted(zip(clf.model.classes_, probs), key=lambda pair: pair[1], reverse=True)
        top = [ProductScore(product=str(p), rbi_category=rbi_category(str(p)), probability=round(float(s), 4))
               for p, s in ranked[:TOP_K]]
        PREDICTIONS.inc(rbi_category=top[0].rbi_category)
        return ClassifyResponse(product=top[0].product, rbi_category=top[0].rbi_category,
                                confidence=top[0].probability, top=top,
                                model_uri=clf.uri, model_version=clf.version)

    @app.post("/embed", response_model=EmbedResponse)
    def embed(body: EmbedRequest, request: Request) -> EmbedResponse:
        emb: Embedder = request.app.state.embedder
        vectors = [[float(x) for x in row] for row in emb.encode(body.texts)]
        ITEMS.inc(len(vectors), op="embed")
        return EmbedResponse(model=emb.model_name, dim=len(vectors[0]), vectors=vectors)

    @app.post("/rerank", response_model=RerankResponse)
    def rerank(body: RerankRequest, request: Request) -> RerankResponse:
        rr: Reranker = request.app.state.reranker
        ITEMS.inc(len(body.passages), op="rerank")
        return RerankResponse(model=rr.model_name, scores=rr.score(body.query, body.passages))

    return app


setup_logging("ml-service")  # JSON lines; LOG_FORMAT=text for plain ones
app = create_app()
