"""Model (c) evaluation and the Stage 3 results table.

Groq's free tier allows about 200k tokens a day (~530 complaints for
qwen3.8-27b), so model (c) runs on a fixed 500-row stratified sample of the
test set, and every answer is cached on disk. Run this again after the
daily window frees up and it resumes where it stopped:

    uv run python -m ml_service.llm_eval

Models (a) and (b) are not retrained here: train.py saves their per-row
test predictions, and the table is rebuilt from those files.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence

import mlflow
import pandas as pd
from sklearn.metrics import accuracy_score

from ml_service import tracking
from ml_service.data import SEED, load_split
from ml_service.labels import UNMAPPED, rbi_category
from ml_service.llm_zero_shot import INVALID, AnswerCache, GroqZeroShot, groq_api_key
from ml_service.models import macro_f1

log = logging.getLogger(__name__)

SAMPLE_SIZE = 500
PRED_DIR = tracking.ARTIFACTS / "predictions"
LLM_CACHE_DIR = tracking.ARTIFACTS / "llm_cache"
LLM_NAME = "c_groq_zero_shot"
TRAINED_MODELS = ("a_tfidf_logreg", "b_minilm_lightgbm")


# ---------------------------------------------------------------- sample and saved predictions


def llm_sample(test: pd.DataFrame, n: int = SAMPLE_SIZE, seed: int = SEED) -> pd.DataFrame:
    """Stratified sample of the test set, in shuffled order.

    Shuffled so that a run cut short by the daily limit covers all classes,
    not just the first few in label order.
    """
    if len(test) > n:
        frac = n / len(test)
        # Pick row indexes per class (pandas 3's groupby.apply drops the `label` column).
        picked = [i for _, g in test.groupby("label")
                  for i in g.sample(max(1, round(len(g) * frac)), random_state=seed).index]
        test = test.loc[picked]
    return test.sample(frac=1, random_state=seed).reset_index(drop=True)


def save_predictions(name: str, ids: Sequence[int], preds: Sequence[str], **summary: float | None) -> None:
    PRED_DIR.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"complaint_id": list(ids), "pred": list(preds)}).to_csv(PRED_DIR / f"{name}.csv", index=False)
    path = PRED_DIR / "summary.json"
    all_summary = json.loads(path.read_text()) if path.exists() else {}
    all_summary[name] = summary
    path.write_text(json.dumps(all_summary, indent=2))


def load_predictions(name: str) -> pd.Series:
    df = pd.read_csv(PRED_DIR / f"{name}.csv")
    return df.set_index("complaint_id")["pred"]


def load_summary() -> dict:
    path = PRED_DIR / "summary.json"
    return json.loads(path.read_text()) if path.exists() else {}


# ---------------------------------------------------------------- metrics and table


def to_rbi(labels: Sequence[str]) -> list[str]:
    return [UNMAPPED if p == INVALID else rbi_category(p) for p in labels]


def metrics_row(name: str, truth: pd.DataFrame, pred: Sequence[str], **extra: object) -> dict:
    pred = list(pred)
    return {
        "model": name,
        "test_rows": len(truth),
        "test_macro_f1": macro_f1(truth["label"], pred),
        "test_rbi_macro_f1": macro_f1(truth["rbi"], to_rbi(pred)),
        "test_accuracy": float(accuracy_score(truth["label"], pred)),
        **extra,
    }


def results_rows(test: pd.DataFrame, llm_answers: dict[int, str], sample_size: int,
                 llm_tokens: dict[int, int] | None = None) -> list[dict]:
    """(a) and (b) on the full test set; then (c) and (a)/(b) on the rows (c) answered."""
    summary = load_summary()
    preds = {name: load_predictions(name) for name in TRAINED_MODELS if (PRED_DIR / f"{name}.csv").exists()}
    rows = [
        metrics_row(name, test, p.loc[test["complaint_id"]], **summary.get(name, {}))
        for name, p in preds.items()
    ]
    if llm_answers:
        answered = test[test["complaint_id"].isin(llm_answers)]
        label = LLM_NAME if len(answered) == sample_size else f"{LLM_NAME} (partial {len(answered)}/{sample_size})"
        rows.append(metrics_row(label, answered, [llm_answers[i] for i in answered["complaint_id"]],
                                tokens_per_complaint=mean_tokens(llm_tokens or {}, answered["complaint_id"])))
        rows += [metrics_row(f"{name} (same {len(answered)} rows)", answered, p.loc[answered["complaint_id"]])
                 for name, p in preds.items()]
    return rows


def mean_tokens(tokens: dict[int, int], ids: Sequence[int]) -> float | None:
    """Mean Groq tokens per complaint over the rows that recorded them (older cache rows didn't)."""
    known = [tokens[i] for i in ids if i in tokens]
    return sum(known) / len(known) if known else None


HEADERS = ["model", "test_rows", "val_macro_f1", "test_macro_f1", "test_rbi_macro_f1", "test_accuracy",
           "fit_seconds", "tokens_per_complaint"]


def format_table(rows: list[dict]) -> str:
    cells = [[_fmt(r.get(h)) for h in HEADERS] for r in rows]
    widths = [max(len(h), *(len(c[i]) for c in cells)) for i, h in enumerate(HEADERS)]
    line = lambda vals: "| " + " | ".join(v.ljust(w) for v, w in zip(vals, widths)) + " |"  # noqa: E731
    sep = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    return "\n".join([line(HEADERS), sep, *map(line, cells)])


def _fmt(v: object) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.1f}" if v > 1 else f"{v:.4f}"
    return str(v)


# ---------------------------------------------------------------- run


def run_llm(test: pd.DataFrame) -> tuple[dict[int, str], dict[int, int], str]:
    """Answer the sample (resuming from cache). Returns (answers, tokens per answer, status line)."""
    key = groq_api_key()
    if not key:
        return {}, {}, "(c) Groq zero-shot: SKIPPED - GROQ_API_KEY is empty in .env"
    sample = llm_sample(test)
    model = GroqZeroShot(key)
    cache = AnswerCache.for_model(model.model, LLM_CACHE_DIR)
    complete = model.answer_all(sample["complaint_id"].tolist(), sample["text"].tolist(), cache)
    answers = {i: cache.answers[i] for i in sample["complaint_id"] if i in cache}
    tokens = {i: cache.tokens[i] for i in answers if i in cache.tokens}
    if complete:
        _log_llm_run(model, sample, answers, tokens)
        status = f"(c) Groq zero-shot ({model.model}): complete, {len(answers)}/{len(sample)} rows"
    else:
        status = (f"(c) Groq zero-shot ({model.model}): PARTIAL, {len(answers)}/{len(sample)} rows answered. "
                  "Daily limit or failed calls - rerun `uv run python -m ml_service.llm_eval` later to resume.")
    return answers, tokens, status


def _log_llm_run(model: GroqZeroShot, sample: pd.DataFrame, answers: dict[int, str],
                 tokens: dict[int, int]) -> None:
    pred = [answers[i] for i in sample["complaint_id"]]
    row = metrics_row(LLM_NAME, sample, pred)
    with mlflow.start_run(run_name=LLM_NAME):
        mlflow.log_params(model.params | {"test_sample": len(sample), "seed": SEED})
        mlflow.log_metrics({k: v for k, v in row.items() if k.startswith("test_") and isinstance(v, float)})
        mlflow.log_metric("invalid_answers", sum(p == INVALID for p in pred))
        per_complaint = mean_tokens(tokens, sample["complaint_id"])
        if per_complaint is not None:
            mlflow.log_metric("tokens_per_complaint", per_complaint)
            mlflow.log_metric("rows_with_token_counts", len(tokens))


def report(test: pd.DataFrame) -> None:
    answers, tokens, status = run_llm(test)
    print("\nStage 3 results (macro-F1 on the untouched test set)\n")
    print(format_table(results_rows(test, answers, min(SAMPLE_SIZE, len(test)), tokens)))
    print(f"\n{status}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    tracking.setup()
    report(load_split().test)


if __name__ == "__main__":
    main()
