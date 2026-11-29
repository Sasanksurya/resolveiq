"""Stage 3: train and compare three complaint classifiers.

Run:  uv run python -m ml_service.train

Order matters: every model is fitted and chosen using train/val only.
The test set is scored once, at the end, after all choices are made.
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
from sklearn.metrics import accuracy_score, classification_report

from ml_service import tracking
from ml_service.data import SEED, Split, load_split
from ml_service.labels import UNMAPPED, rbi_category
from ml_service.llm_zero_shot import INVALID, GroqZeroShot, groq_api_key
from ml_service.models import EmbeddingLGBM, TfidfLogReg, fit_embedding_lgbm, fit_tfidf_logreg, macro_f1

log = logging.getLogger("ml_service.train")

LLM_TEST_SAMPLE = 1000


@dataclass
class Trained:
    name: str
    model: object
    run_id: str
    val_f1: float | None
    fit_seconds: float


def to_rbi(labels: list[str]) -> list[str]:
    return [UNMAPPED if p == INVALID else rbi_category(p) for p in labels]


def stratified_sample(df: pd.DataFrame, n: int) -> pd.DataFrame:
    if len(df) <= n:
        return df
    frac = n / len(df)
    return (df.groupby("label", group_keys=False)
              .apply(lambda g: g.sample(max(1, round(len(g) * frac)), random_state=SEED))
              .reset_index(drop=True))


def train_model(name: str, fit, parts: Split) -> Trained:
    with mlflow.start_run(run_name=name) as run:
        start = time.perf_counter()
        model = fit(parts.train, parts.val)
        seconds = time.perf_counter() - start
        kwargs = {"cache_name": "val"} if isinstance(model, EmbeddingLGBM) else {}
        val_f1 = macro_f1(parts.val["label"], model.predict(parts.val["text"].tolist(), **kwargs))
        mlflow.log_params({k: str(v) for k, v in model.params.items()})
        mlflow.log_params({"seed": SEED, "train_rows": len(parts.train), "val_rows": len(parts.val)})
        mlflow.log_metrics({"val_macro_f1": val_f1, "fit_seconds": seconds})
    return Trained(name, model, run.info.run_id, val_f1, seconds)


def score_on_test(t: Trained, test: pd.DataFrame) -> dict:
    """The single look at the test set for this model."""
    kwargs = {"cache_name": "test"} if isinstance(t.model, EmbeddingLGBM) else {}
    pred = t.model.predict(test["text"].tolist(), **kwargs)
    row = {
        "model": t.name,
        "test_rows": len(test),
        "val_macro_f1": t.val_f1,
        "test_macro_f1": macro_f1(test["label"], pred),
        "test_rbi_macro_f1": macro_f1(test["rbi"], to_rbi(pred)),
        "test_accuracy": float(accuracy_score(test["label"], pred)),
        "fit_seconds": t.fit_seconds,
    }
    report = classification_report(test["label"], pred, zero_division=0, digits=3)
    with mlflow.start_run(run_id=t.run_id):
        mlflow.log_metrics({k: v for k, v in row.items() if k.startswith("test_") and v is not None})
        mlflow.log_text(report, "test_classification_report.txt")
    log.info("%s per-class report on test:\n%s", t.name, report)
    return row


def format_table(rows: list[dict]) -> str:
    headers = ["model", "test_rows", "val_macro_f1", "test_macro_f1", "test_rbi_macro_f1", "test_accuracy", "fit_seconds"]
    cells = [[_fmt(r.get(h)) for h in headers] for r in rows]
    widths = [max(len(h), *(len(c[i]) for c in cells)) for i, h in enumerate(headers)]
    line = lambda vals: "| " + " | ".join(v.ljust(w) for v, w in zip(vals, widths)) + " |"  # noqa: E731
    sep = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    return "\n".join([line(headers), sep, *map(line, cells)])


def _fmt(v: object) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.1f}" if v > 1 else f"{v:.4f}"
    return str(v)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    tracking.setup()
    parts = load_split()

    trained = [train_model("a_tfidf_logreg", fit_tfidf_logreg, parts)]
    gc.collect()
    trained.append(train_model("b_minilm_lightgbm", fit_embedding_lgbm, parts))

    key = groq_api_key()
    llm: Trained | None = None
    if key:
        llm = Trained("c_groq_zero_shot", GroqZeroShot(key), "", None, 0.0)
    else:
        log.warning("GROQ_API_KEY is empty: skipping model (c), the Groq zero-shot classifier")

    # ---- test set: first and only use ----
    rows = [score_on_test(t, parts.test) for t in trained]
    if llm:
        sample = stratified_sample(parts.test, LLM_TEST_SAMPLE)
        with mlflow.start_run(run_name=llm.name) as run:
            llm.run_id = run.info.run_id
            mlflow.log_params(llm.model.params | {"test_sample": len(sample)})
        rows += [score_on_test(llm, sample)]
        rows += [{**score_on_test(t, sample), "model": f"{t.name} (same sample)"} for t in trained]

    best = max(trained, key=lambda t: t.val_f1 or 0.0)
    with mlflow.start_run(run_id=best.run_id), tempfile.TemporaryDirectory() as tmp:
        mlflow.set_tag("selected", "best_val_macro_f1")
        uri = tracking.log_and_register(best.model, Path(tmp))

    print("\nStage 3 results (macro-F1 on the untouched test set)\n")
    print(format_table(rows))
    if not llm:
        print("\n(c) Groq zero-shot: SKIPPED - GROQ_API_KEY is empty in .env")
    print(f"\nBest by validation macro-F1: {best.name} -> registered as "
          f"'{tracking.REGISTERED_NAME}' ({uri})")


if __name__ == "__main__":
    main()
