"""Prefect flow: RBI clause re-index + retrieval evaluation, with recall@5 tracked in MLflow.

    uv run python rbi_retrieval_flow.py                          # in-memory index, nothing written to Postgres
    uv run python rbi_retrieval_flow.py --reindex-db             # also re-index riq.rbi_chunks (DATABASE_URL)
    uv run python rbi_retrieval_flow.py --ml-url http://127.0.0.1:8002 --k 5

Tasks (each retried once by Prefect, each visible in the local Prefect UI if you run `prefect server start`):
1. load_clauses   - config/rbi_clauses.yaml
2. embed_clauses  - ml-service /embed (all-MiniLM). If ml-service is down: None -> BM25-only, noted.
3. reindex_db     - optional: the same upsert the pipeline uses (index_rbi.index), only with --reindex-db.
4. load_cases     - golden cases that name the clause the reply must cite (eval/golden/golden.jsonl).
5. evaluate       - the real `retrieve()` (rule filter, pgvector-style cosine, BM25, RRF, cross-encoder)
                    against an in-memory store holding the vectors from step 2; recall@k, MRR, per language.
6. log_to_mlflow  - one run in experiment `riq-retrieval`; recall@k is compared with the previous run and a
                    drop beyond config/quality_rules.yaml's rate_tolerance tags it regression=true (exit 3).

Retrieval is measured on its own: the case's expected RBI category, mistake type and bank facts (loan type
and start date, account type) are passed in, so a classifier or Verify miss doesn't count against retrieval.
No LLM is called. Prefect runs locally (an ephemeral API
under PREFECT_HOME); no Prefect Cloud account.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import yaml

os.environ.setdefault("PREFECT_SERVER_ANALYTICS_ENABLED", "false")  # no telemetry (and no sqlite lock noise)
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

from prefect import flow, get_run_logger, task  # noqa: E402
from riq_pipeline.ml_client import MLClient, MLServiceError  # noqa: E402
from riq_pipeline.rbi_clauses import Clause  # noqa: E402
from riq_pipeline.rbi_clauses import load_clauses as _load_clauses  # noqa: E402
from riq_pipeline.redact import redact  # noqa: E402
from riq_pipeline.retrieve import retrieve  # noqa: E402
from riq_pipeline.schemas import MistakeType, VerifiedFacts  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
GOLDEN = REPO / "eval" / "golden" / "golden.jsonl"
RULES = REPO / "config" / "quality_rules.yaml"
EXPERIMENT = "riq-retrieval"
ALERT_EXIT = 3
GOLDEN_AS_OF = date(2026, 11, 28)  # the date the golden set's answers are computed for


class MemoryStore:
    """ChunkStore in memory: the same contract as PgChunkStore (cosine distance = pgvector's <=>)."""

    def __init__(self, clauses: Sequence[Clause], vectors: Sequence[Sequence[float]] | None) -> None:
        self._clauses = list(clauses)
        self._vectors = None if vectors is None else np.asarray(vectors, dtype=np.float32)

    def clauses(self, rules):
        return [c for c in self._clauses if c.rule in rules]

    def nearest(self, vector, rules, limit):
        if self._vectors is None:
            return []
        v = np.asarray(vector, dtype=np.float32)
        sims = self._vectors @ v / (np.linalg.norm(self._vectors, axis=1) * np.linalg.norm(v) + 1e-12)
        order = sorted(range(len(self._clauses)), key=lambda i: (-sims[i], self._clauses[i].id))
        return [self._clauses[i].id for i in order if self._clauses[i].rule in rules][:limit]


class NoML:
    """Stands in for ml-service when it is down: retrieve() then degrades to BM25 + RRF."""

    def embed(self, texts):
        raise MLServiceError("ml-service unavailable")

    def rerank(self, query, passages):
        raise MLServiceError("ml-service unavailable")


@task(retries=1)
def load_clauses() -> tuple[Clause, ...]:
    return _load_clauses()


@task(retries=1, retry_delay_seconds=2)
def embed_clauses(clauses: tuple[Clause, ...], ml_url: str | None) -> list[list[float]] | None:
    if not ml_url:
        return None
    try:
        return MLClient(ml_url, 120.0).embed([c.search_text() for c in clauses])
    except (MLServiceError, OSError) as exc:
        get_run_logger().warning("embedding skipped, BM25 only: %s", exc)
        return None


@task(retries=1)
def reindex_db(clauses: tuple[Clause, ...], ml_url: str) -> dict:
    from riq_pipeline.index_rbi import connect, index

    with connect() as conn:
        return index(conn, MLClient(ml_url, 120.0), clauses)


@task
def load_cases(path: Path = GOLDEN) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r["expected"].get("clause_id")]


def recall_at(ranked: list[str], expected: str, k: int) -> float:
    return 1.0 if expected in ranked[:k] else 0.0


def reciprocal_rank(ranked: list[str], expected: str) -> float:
    return 1.0 / (ranked.index(expected) + 1) if expected in ranked else 0.0


def case_facts(case: dict) -> VerifiedFacts | None:
    """What Verify would have handed retrieval for this golden case."""
    e = case["expected"]
    if not e.get("mistake_type"):
        return None
    return VerifiedFacts(verified=True, customer_id=case["customer_id"], mistake_type=e["mistake_type"],
                         as_of_date=GOLDEN_AS_OF, loan_type=e.get("loan_type"),
                         loan_sanctioned_on=e.get("loan_sanctioned_on"), account_type=e.get("account_type"))


@task
def evaluate(clauses: tuple[Clause, ...], vectors, cases: list[dict], ml_url: str | None, k: int) -> dict:
    store = MemoryStore(clauses, vectors)
    ml = MLClient(ml_url, 120.0) if ml_url and vectors is not None else NoML()
    hits, rr, by_lang, misses, modes = [], [], {}, [], set()
    for case in cases:
        e = case["expected"]
        mistake = MistakeType[e["mistake_type"]] if e.get("mistake_type") else None
        r = retrieve(redact(case["text"]).text, e["rbi_category"], mistake, store, ml,
                     datetime.fromisoformat(case["filed_at"]), top_k=k,
                     facts=case_facts(case))  # type: ignore[arg-type]
        ranked = [c.id for c in r.clauses]
        modes.add(("vectors" if r.used_vectors else "bm25") + ("+rerank" if r.reranked else ""))
        hit = recall_at(ranked, e["clause_id"], k)
        hits.append(hit)
        rr.append(reciprocal_rank(ranked, e["clause_id"]))
        by_lang.setdefault(case["language"], []).append(hit)
        if not hit:
            misses.append({"id": case["id"], "expected": e["clause_id"], "got": ranked})
    metrics = {f"recall_at_{k}": float(np.mean(hits)), "mrr": float(np.mean(rr)), "cases": len(cases)}
    metrics |= {f"recall_at_{k}.{lang}": float(np.mean(v)) for lang, v in sorted(by_lang.items())}
    return {"metrics": metrics, "misses": misses, "mode": ",".join(sorted(modes)), "k": k}


def tracking_uri() -> str:
    return os.environ.get("MLFLOW_TRACKING_URI") or f"sqlite:///{REPO / 'services/ml-service/artifacts/mlflow.db'}"


@task
def log_to_mlflow(result: dict, reindexed: dict | None) -> dict:
    import mlflow

    mlflow.set_tracking_uri(tracking_uri())
    if mlflow.get_experiment_by_name(EXPERIMENT) is None:
        mlflow.create_experiment(EXPERIMENT)
    mlflow.set_experiment(EXPERIMENT)
    key, tol = f"recall_at_{result['k']}", float(yaml.safe_load(RULES.read_text())["rate_tolerance"])
    prev = mlflow.search_runs(experiment_names=[EXPERIMENT], output_format="list", max_results=1,
                              filter_string=f"params.mode = '{result['mode']}'", order_by=["start_time DESC"])
    before = prev[0].data.metrics.get(key) if prev else None
    now = result["metrics"][key]
    regression = before is not None and before - now > tol
    with mlflow.start_run(run_name=f"retrieval-{datetime.now(UTC):%Y%m%dT%H%M%S}") as run:
        mlflow.log_params({"mode": result["mode"], "k": result["k"], "golden": GOLDEN.name,
                           "reindexed_db": bool(reindexed)})
        mlflow.log_metrics(result["metrics"])
        mlflow.set_tags({"regression": str(regression).lower(), "compared_with": prev[0].info.run_id if prev else "none"})
        mlflow.log_dict({"misses": result["misses"], "reindex": reindexed}, "retrieval_report.json")
    return {"run_id": run.info.run_id, "regression": regression, "previous": before, key: now}


@flow(name="rbi-retrieval", log_prints=True)
def rbi_retrieval(ml_url: str | None = "http://127.0.0.1:8002", k: int = 5, reindex: bool = False) -> dict:
    clauses = load_clauses()
    vectors = embed_clauses(clauses, ml_url)
    reindexed = reindex_db(clauses, ml_url) if reindex and ml_url else None
    result = evaluate(clauses, vectors, load_cases(), ml_url, k)
    logged = log_to_mlflow(result, reindexed)
    m = result["metrics"]
    print(f"recall@{k} {m[f'recall_at_{k}']:.3f}  MRR {m['mrr']:.3f}  ({m['cases']} cases, {result['mode']}); "
          f"MLflow run {logged['run_id']} in {EXPERIMENT}; previous {logged['previous']}; "
          f"regression {logged['regression']}")
    return {**result, **logged}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--ml-url", default=os.environ.get("ML_SERVICE_URL", "http://127.0.0.1:8002"))
    p.add_argument("--no-ml", action="store_true", help="BM25 only (no ml-service)")
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--reindex-db", action="store_true")
    p.add_argument("--json", type=Path, help="also write the result here")
    a = p.parse_args(argv)
    out = rbi_retrieval(None if a.no_ml else a.ml_url, a.k, a.reindex_db)
    if a.json:
        a.json.write_text(json.dumps(out, indent=2, default=str))
    return ALERT_EXIT if out["regression"] else 0


if __name__ == "__main__":
    sys.exit(main())
