"""The ml-service's three models, in-process and without torch or scikit-learn (ML_BACKEND=onnx).

Used where there is no room for a separate ml-service: the single 512 MB production
container. LocalML has the same classify / embed / rerank methods as ml_client.MLClient.

* embed:    all-MiniLM-L6-v2 on ONNX Runtime (mean pooling + L2 normalise, as sentence-transformers does)
* rerank:   ms-marco-MiniLM-L-6-v2 cross-encoder on ONNX Runtime (raw logit)
* classify: the Stage 3 TF-IDF + logistic regression, computed with NumPy from arrays that
            export_classifier() writes once from the registered model

The weights are the same full-precision ones the torch path uses, so scores match it.
Model files live in ONNX_MODEL_DIR (built by scripts/fetch_onnx_models.py):
embed/ and rerank/ (model.onnx, model.data, tokenizer.json), classifier/ (*.npy, classes.json).
Weights and classifier arrays are memory-mapped, so much of them is reclaimable file cache.

Memory comes first here: one thread, no ORT memory arena, no weight pre-packing, small
batches, one inference at a time, and each model is loaded on its first use.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import unicodedata
from collections import Counter
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from riq_pipeline.classify import CATEGORY_MAP
from riq_pipeline.ml_client import MLServiceError, ModelPrediction, ModelScore

log = logging.getLogger(__name__)

EMBED_MAX_TOKENS = 256  # all-MiniLM-L6-v2 max_seq_length
EMBED_MAX_CHARS = 2000  # ml_service.models.MAX_CHARS
RERANK_MAX_TOKENS = 512
EMBED_BATCH = 8
RERANK_BATCH = 4
TOP_K = 3
TOKEN = re.compile(r"(?u)\b\w\w+\b")  # scikit-learn's default token pattern
UNMAPPED = "UNMAPPED"


# ---------- classifier: TF-IDF + logistic regression in NumPy ----------


def _strip_accents(text: str) -> str:
    """scikit-learn's strip_accents="unicode"."""
    if text.isascii():
        return text
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def terms(text: str) -> list[str]:
    """Unigrams and bigrams exactly as TfidfVectorizer(ngram_range=(1, 2)) makes them."""
    words = TOKEN.findall(_strip_accents(text.lower()))
    return words + [f"{a} {b}" for a, b in zip(words, words[1:])]


def term_hash(term: str) -> int:
    return int.from_bytes(hashlib.blake2b(term.encode(), digest_size=8).digest(), "little")


def export_classifier(pipeline: Any, out_dir: Path) -> None:
    """Write a fitted sklearn Pipeline(tfidf, lr) as plain arrays. Build-time only.

    The vocabulary is stored as sorted 64-bit hashes: 1.6 MB instead of a dict of
    200,000 strings. A collision would merge two terms, so it is checked here.
    """
    tfidf, lr = pipeline.named_steps["tfidf"], pipeline.named_steps["lr"]
    params = tfidf.get_params()
    expected = {"ngram_range": (1, 2), "strip_accents": "unicode", "sublinear_tf": True, "lowercase": True,
                "norm": "l2", "use_idf": True, "stop_words": None, "analyzer": "word", "binary": False}
    wrong = {k: params[k] for k, v in expected.items() if params[k] != v}
    if wrong or len(lr.classes_) < 3:
        raise ValueError(f"classifier settings this code does not reproduce: {wrong or 'binary model'}")
    hashes = np.zeros(len(tfidf.vocabulary_), dtype=np.uint64)
    for term, column in tfidf.vocabulary_.items():
        hashes[column] = term_hash(term)
    order = np.argsort(hashes)
    if len(np.unique(hashes)) != len(hashes):
        raise ValueError("term hash collision in the vocabulary")
    out_dir.mkdir(parents=True, exist_ok=True)
    np.save(out_dir / "hashes.npy", hashes[order])
    np.save(out_dir / "idf.npy", tfidf.idf_[order].astype(np.float32))
    np.save(out_dir / "coef.npy", lr.coef_[:, order].astype(np.float32))
    np.save(out_dir / "intercept.npy", lr.intercept_.astype(np.float32))
    (out_dir / "classes.json").write_text(json.dumps([str(c) for c in lr.classes_]), encoding="utf-8")


class Classifier:
    def __init__(self, model_dir: Path) -> None:
        # Memory-mapped: the arrays stay file-backed, so the kernel can drop and re-read them.
        self.hashes = np.load(model_dir / "hashes.npy", mmap_mode="r")
        self.idf = np.load(model_dir / "idf.npy", mmap_mode="r")
        self.coef = np.load(model_dir / "coef.npy", mmap_mode="r")
        self.intercept = np.load(model_dir / "intercept.npy")
        self.classes: list[str] = json.loads((model_dir / "classes.json").read_text(encoding="utf-8"))

    def predict_proba(self, text: str) -> np.ndarray:
        counts = Counter(terms(text))
        scores = np.array(self.intercept, dtype=np.float64)
        if counts:
            wanted = np.array([term_hash(t) for t in counts], dtype=np.uint64)
            columns = np.minimum(np.searchsorted(self.hashes, wanted), len(self.hashes) - 1)
            known = self.hashes[columns] == wanted
            if known.any():
                tf = np.array([1.0 + math.log(n) for n in counts.values()])[known]
                columns = columns[known]
                weights = tf * self.idf[columns]
                weights /= np.linalg.norm(weights)
                scores += self.coef[:, columns] @ weights
        exp = np.exp(scores - scores.max())
        return exp / exp.sum()


# ---------- ONNX models ----------


class OnnxModel:
    """One ONNX model and its tokenizer."""

    def __init__(self, model_dir: Path, max_tokens: int) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        options.enable_mem_pattern = False
        options.add_session_config_entry("session.disable_prepacking", "1")  # about 55 MB less per model
        self.session = ort.InferenceSession(str(model_dir / "model.onnx"), options,
                                            providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=max_tokens)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")  # to the longest in the batch

    def run(self, batch: list) -> tuple[np.ndarray, np.ndarray]:
        """(first model output, attention mask) for texts or (query, passage) pairs."""
        encoded = self.tokenizer.encode_batch(batch)
        feed = {"input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in encoded], dtype=np.int64)}
        output = self.session.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
        return output, feed["attention_mask"]


def mean_pool(hidden: np.ndarray, mask: np.ndarray) -> np.ndarray:
    weights = mask[..., None].astype(np.float32)
    pooled = (hidden * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1e-9)
    return pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)


# ---------- the client ----------


class LocalML:
    def __init__(self, model_dir: Path, category_map: Path = CATEGORY_MAP, version: str | None = None) -> None:
        self.model_dir, self.version = model_dir, version
        data = yaml.safe_load(category_map.read_text(encoding="utf-8"))
        self._categories = {p: entry["default"].get("category") or UNMAPPED
                            for p, entry in data["products"].items()}
        self._models: dict[str, Any] = {}
        self._lock = threading.Lock()  # one inference at a time keeps peak memory bounded

    @classmethod
    def from_env(cls) -> LocalML:
        folder = os.environ.get("ONNX_MODEL_DIR", "").strip()
        if not folder:
            raise RuntimeError("ONNX_MODEL_DIR is not set (ML_BACKEND=onnx; see scripts/fetch_onnx_models.py)")
        category_map = Path(os.environ.get("CATEGORY_MAP_PATH") or CATEGORY_MAP)
        return _shared(cls, Path(folder), category_map, os.environ.get("CLASSIFIER_MODEL_VERSION") or None)

    def close(self) -> None:
        self._models.clear()

    def _model(self, name: str) -> Any:
        """Load on first use (the caller holds the lock)."""
        if name not in self._models:
            log.info("loading %s model from %s", name, self.model_dir)
            if name == "classifier":
                self._models[name] = Classifier(self.model_dir / name)
            else:
                max_tokens = EMBED_MAX_TOKENS if name == "embed" else RERANK_MAX_TOKENS
                self._models[name] = OnnxModel(self.model_dir / name, max_tokens)
        return self._models[name]

    def classify(self, text: str) -> ModelPrediction:
        try:
            with self._lock:
                model = self._model("classifier")
                probs = model.predict_proba(text)
            top = [ModelScore(product=model.classes[i], rbi_category=self._categories[model.classes[i]],
                              probability=round(float(probs[i]), 4))
                   for i in np.argsort(-probs, kind="stable")[:TOP_K]]
        except Exception as exc:  # noqa: BLE001 - the pipeline degrades on MLServiceError, as over HTTP
            raise MLServiceError(f"local classify failed: {exc}") from exc
        return ModelPrediction(product=top[0].product, rbi_category=top[0].rbi_category,
                               confidence=top[0].probability, top=top, model_version=self.version)

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        try:
            with self._lock:
                model = self._model("embed")
                for start in range(0, len(texts), EMBED_BATCH):
                    batch = [t[:EMBED_MAX_CHARS].strip() for t in texts[start:start + EMBED_BATCH]]
                    hidden, mask = model.run(batch)
                    vectors += mean_pool(hidden, mask).tolist()
        except Exception as exc:  # noqa: BLE001
            raise MLServiceError(f"local embed failed: {exc}") from exc
        return vectors

    def rerank(self, query: str, passages: Sequence[str]) -> list[float]:
        scores: list[float] = []
        try:
            with self._lock:
                model = self._model("rerank")
                for start in range(0, len(passages), RERANK_BATCH):
                    batch = [(query.strip(), p.strip()) for p in passages[start:start + RERANK_BATCH]]
                    logits, _ = model.run(batch)
                    scores += [float(s) for s in logits[:, 0]]
        except Exception as exc:  # noqa: BLE001
            raise MLServiceError(f"local rerank failed: {exc}") from exc
        return scores


@lru_cache(maxsize=1)
def _shared(cls: type[LocalML], model_dir: Path, category_map: Path, version: str | None) -> LocalML:
    """One client per process: a second one would load its own copy of the models."""
    return cls(model_dir, category_map, version)
