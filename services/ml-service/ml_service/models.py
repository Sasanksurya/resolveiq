"""The three classifiers compared in Stage 3.

Each `fit_*` function trains on `train`, makes its choices on `val` only,
and returns a fitted object with `predict(texts) -> list[str]`.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.pipeline import Pipeline

from ml_service.data import SEED, SERVICE_ROOT

log = logging.getLogger(__name__)

MAX_CHARS = 2000  # Stage 1: keeps 90% of narratives whole
EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBED_CACHE = SERVICE_ROOT / "artifacts" / "embeddings"
CHUNK_SIZE = 256  # texts embedded per step, to keep memory flat on a small machine


class Classifier(Protocol):
    def predict(self, texts: Sequence[str]) -> list[str]: ...


def macro_f1(y_true: Sequence[str], y_pred: Sequence[str]) -> float:
    return float(f1_score(y_true, y_pred, average="macro", zero_division=0))


# ---------------------------------------------------------------- a) TF-IDF + LR


@dataclass
class TfidfLogReg:
    pipeline: Pipeline
    params: dict = field(default_factory=dict)

    def predict(self, texts: Sequence[str]) -> list[str]:
        return list(self.pipeline.predict(list(texts)))


def _tfidf_pipeline(c: float) -> Pipeline:
    return Pipeline(
        [
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), min_df=3, max_features=300_000,
                                      sublinear_tf=True, strip_accents="unicode")),
            ("lr", LogisticRegression(C=c, class_weight="balanced", max_iter=2000, random_state=SEED)),
        ]
    )


def fit_tfidf_logreg(train: pd.DataFrame, val: pd.DataFrame, cs: Sequence[float] = (1.0, 4.0, 16.0)) -> TfidfLogReg:
    """Pick C on validation macro-F1. The vectoriser is refit for each C (simple, small data)."""
    best: tuple[float, float, Pipeline] | None = None
    for c in cs:
        pipe = _tfidf_pipeline(c).fit(train["text"].tolist(), train["label"])
        score = macro_f1(val["label"], pipe.predict(val["text"].tolist()))
        log.info("TF-IDF + LR  C=%s  val macro-F1=%.4f", c, score)
        if best is None or score > best[0]:
            best = (score, c, pipe)
    assert best is not None
    return TfidfLogReg(best[2], {"C": best[1], "ngram_range": "1-2", "min_df": 3, "max_features": 300_000})


# ---------------------------------------------------------------- b) embeddings + LightGBM


def truncate(texts: Sequence[str]) -> list[str]:
    return [t[:MAX_CHARS] for t in texts]


class Encoder:
    """Sentence-transformers wrapper with an on-disk cache per named split."""

    def __init__(self, model_name: str = EMBED_MODEL, cache_dir: Path = EMBED_CACHE) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir
        self._model = None

    @property
    def model(self):
        if self._model is None:
            import torch
            from sentence_transformers import SentenceTransformer

            device = "cuda" if torch.cuda.is_available() else "cpu"
            log.info("Loading %s on %s", self.model_name, device)
            self._model = SentenceTransformer(self.model_name, device=device)
        return self._model

    def encode(self, texts: Sequence[str], cache_name: str | None = None) -> np.ndarray:
        """Embed texts CHUNK_SIZE at a time into a preallocated array.

        With a cache name the array is a memory-mapped .npy file, so the
        vectors live on disk rather than in RAM while we fill them.
        """
        path = self.cache_dir / f"{cache_name}.npy" if cache_name else None
        if path and path.exists():
            cached = np.load(path, mmap_mode="r")
            if len(cached) == len(texts):
                return np.asarray(cached)
        dim = self.model.get_sentence_embedding_dimension()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".partial.npy")
            out = np.lib.format.open_memmap(tmp, mode="w+", dtype=np.float32, shape=(len(texts), dim))
        else:
            out = np.empty((len(texts), dim), dtype=np.float32)
        for start in range(0, len(texts), CHUNK_SIZE):
            chunk = truncate(texts[start:start + CHUNK_SIZE])
            out[start:start + len(chunk)] = self.model.encode(
                chunk, batch_size=64, normalize_embeddings=True, convert_to_numpy=True,
                show_progress_bar=False)
            if cache_name and (start // CHUNK_SIZE) % 40 == 0:
                log.info("Embedding %s: %d/%d", cache_name, start + len(chunk), len(texts))
        if path:
            out.flush()
            del out
            tmp.replace(path)
            return np.asarray(np.load(path, mmap_mode="r"))
        return out


@dataclass
class EmbeddingLGBM:
    encoder: Encoder
    booster: object  # lightgbm.LGBMClassifier
    params: dict = field(default_factory=dict)

    def predict(self, texts: Sequence[str], cache_name: str | None = None) -> list[str]:
        return list(self.booster.predict(self.encoder.encode(texts, cache_name)))


def fit_embedding_lgbm(train: pd.DataFrame, val: pd.DataFrame, encoder: Encoder | None = None) -> EmbeddingLGBM:
    """LightGBM on sentence embeddings; early stopping on validation log-loss."""
    import lightgbm as lgb

    encoder = encoder or Encoder()
    x_train = encoder.encode(train["text"].tolist(), "train")
    x_val = encoder.encode(val["text"].tolist(), "val")
    params = {"n_estimators": 3000, "learning_rate": 0.05, "num_leaves": 31, "min_child_samples": 20,
              "subsample": 0.8, "subsample_freq": 1, "colsample_bytree": 0.8,
              "class_weight": "balanced", "random_state": SEED, "verbose": -1}
    model = lgb.LGBMClassifier(**params)
    model.fit(x_train, train["label"], eval_set=[(x_val, val["label"])], eval_metric="multi_logloss",
              callbacks=[lgb.early_stopping(100, verbose=False), lgb.log_evaluation(200)])
    fitted = EmbeddingLGBM(encoder, model, {**params, "best_iteration": model.best_iteration_,
                                            "embed_model": encoder.model_name, "max_chars": MAX_CHARS})
    score = macro_f1(val["label"], fitted.predict(val["text"].tolist(), "val"))
    log.info("Embeddings + LightGBM  best_iter=%s  val macro-F1=%.4f", model.best_iteration_, score)
    return fitted
