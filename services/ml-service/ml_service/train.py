"""Stage 3: train and compare the complaint classifiers.

Run:  uv run python -m ml_service.train

Order matters: every model is fitted and chosen using train/val only.
The test set is scored once, at the end, after all choices are made.
Model (c), the Groq zero-shot classifier, runs from ml_service.llm_eval
(called at the end here, and resumable on its own).
"""

from __future__ import annotations

import gc
import logging
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import mlflow
import pandas as pd
from sklearn.metrics import classification_report

from ml_service import llm_eval, promotion, tracking
from ml_service.data import SEED, Split, load_split
from ml_service.models import EmbeddingLGBM, fit_embedding_lgbm, fit_tfidf_logreg, macro_f1

log = logging.getLogger("ml_service.train")


@dataclass
class Trained:
    name: str
    model: object
    run_id: str
    val_f1: float
    fit_seconds: float


def _predict(model: object, texts: list[str], cache_name: str) -> list[str]:
    if isinstance(model, EmbeddingLGBM):
        return model.predict(texts, cache_name=cache_name)
    return model.predict(texts)  # type: ignore[attr-defined]


def train_model(name: str, fit, parts: Split) -> Trained:
    with mlflow.start_run(run_name=name) as run:
        start = time.perf_counter()
        model = fit(parts.train, parts.val)
        seconds = time.perf_counter() - start
        val_f1 = macro_f1(parts.val["label"], _predict(model, parts.val["text"].tolist(), "val"))
        mlflow.log_params({k: str(v) for k, v in model.params.items()})
        mlflow.log_params({"seed": SEED, "train_rows": len(parts.train), "val_rows": len(parts.val)})
        mlflow.log_metrics({"val_macro_f1": val_f1, "fit_seconds": seconds})
    return Trained(name, model, run.info.run_id, val_f1, seconds)


def score_on_test(t: Trained, test: pd.DataFrame) -> None:
    """The single look at the test set for this model. Saves per-row predictions."""
    pred = _predict(t.model, test["text"].tolist(), "test")
    llm_eval.save_predictions(t.name, test["complaint_id"], pred, val_macro_f1=t.val_f1, fit_seconds=t.fit_seconds)
    row = llm_eval.metrics_row(t.name, test, pred)
    report = classification_report(test["label"], pred, zero_division=0, digits=3)
    with mlflow.start_run(run_id=t.run_id):
        mlflow.log_metrics({k: v for k, v in row.items() if k.startswith("test_") and isinstance(v, float)})
        promotion.log_eval(test["label"].tolist(), list(pred))  # per-category F1 for the promotion gate
        mlflow.log_text(report, "test_classification_report.txt")
    log.info("%s per-class report on test:\n%s", t.name, report)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    tracking.setup()
    parts = load_split()

    trained = [train_model("a_tfidf_logreg", fit_tfidf_logreg, parts)]
    gc.collect()
    trained.append(train_model("b_minilm_lightgbm", fit_embedding_lgbm, parts))

    # ---- test set: first and only use ----
    for t in trained:
        score_on_test(t, parts.test)

    best = max(trained, key=lambda t: t.val_f1)
    with mlflow.start_run(run_id=best.run_id), tempfile.TemporaryDirectory() as tmp:
        mlflow.set_tag("selected", "best_val_macro_f1")
        uri = tracking.log_and_register(best.model, Path(tmp))

    llm_eval.report(parts.test)
    print(f"\nBest by validation macro-F1: {best.name} -> registered as "
          f"'{tracking.REGISTERED_NAME}' ({uri})")


if __name__ == "__main__":
    main()
