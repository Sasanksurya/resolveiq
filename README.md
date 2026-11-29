# ResolveIQ

AI complaint intelligence platform for banks and fintechs. It classifies and de-duplicates customer complaints, drafts replies grounded in RBI rules for a human to approve, and alerts managers when a complaint type spikes.

> Portfolio project. Bank data is simulated; complaint text is based on the public CFPB dataset.

See [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md) for the full plan and [CLAUDE.md](CLAUDE.md) for architecture and rules.

## Quick start

Requires Docker with Compose v2.

```bash
cp .env.example .env        # then fill in local values (at least POSTGRES_*)
docker compose up -d        # starts Postgres 17 + pgvector
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Inside psql:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

Stop with `docker compose down`. Data persists in the `pgdata` volume. To wipe it, run `docker compose down -v`.

## Data source

Complaint text comes from the CFPB Consumer Complaint Database. **The CFPB stopped publishing complaint narratives:** it announced the change on 14 Aug 2026 ([press release](https://www.consumerfinance.gov/about-us/newsroom/the-cfpb-to-cease-discretionary-publication-of-complaint-narratives-and-visualizations/)), and narratives were removed from the published data in Release 24, Sep 2026 ([release notes](https://cfpb.github.io/api/ccdb/release-notes.html)). So ResolveIQ uses a point-in-time extract that still has them: the Hugging Face dataset [`davidheineman/consumer-finance-complaints-large`](https://huggingface.co/datasets/davidheineman/consumer-finance-complaints-large), pinned to commit `44cfa170`.

- Snapshot date range: 2011-12-01 to 2025-01-02 (7.18M complaints, 2.37M with narratives)
- Loaded into `cfpb_complaints`: 100,000 complaints with narratives, sampled with seed 42 from the 2 years before the newest date (2023-01-02 to 2025-01-02)

To load it (requires [uv](https://docs.astral.sh/uv/); downloads about 1.4 GB into git-ignored `data/raw/`):

```bash
cd pipelines && uv run pytest && uv run python ingest_cfpb.py
```

Details and caveats: [docs/data_notes.md](docs/data_notes.md).

## Mock bank (simulated data)

`services/mock-bank` is a read-only FastAPI stand-in for a bank's core-banking system. **All customers, accounts, loans and transactions in it are fake**, generated with Faker (Indian locale, seed 42). No real customer data is used.

```bash
cd services/mock-bank && uv run python seed.py && cd -   # (re)builds "bank", "bank_eval" and the API role
docker compose up -d --build mock-bank
curl http://127.0.0.1:8001/health
```

The seed also plants known mistakes (failed UPI, ATM not dispensed, duplicate card charges, undisclosed loan fees, wrong minimum-balance charges) with an answer key in the `bank_eval` schema. The API logs in as a read-only role (`MOCK_BANK_DB_USER`) that can read `bank` and has no access to `bank_eval`. Seeding needs `DATABASE_URL` (admin), `MOCK_BANK_DB_USER`/`MOCK_BANK_DB_PASSWORD` and `TEST_CUSTOMER_EMAIL`/`TEST_CUSTOMER_PHONE` in `.env`.

Endpoints: `GET /health`, `GET /customers/{id}`, `GET /accounts/{id}/transactions?limit=&offset=`, `GET /transactions/{ref}`. Interactive docs are at http://127.0.0.1:8001/docs. Tests: `cd services/mock-bank && uv run pytest`.

## Complaint classifier (Stage 3)

`services/ml-service` predicts the CFPB product from the complaint narrative and maps it to an RBI category with `config/category_map.yaml` (product-level default).

```bash
cd services/ml-service && uv run pytest && uv run python -m ml_service.train
```

- Labels: the 14 raw product names are normalised to the 11 current ones (CFPB renamed products on 2023-08-25; two old products are split by sub-product).
- Data: the 100k rows lose 25,690 duplicate narratives (form letters), leaving 74,310. Stratified 70/15/15 split, seed 42. The test set is scored once, after all model choices.
- Tracking: MLflow, SQLite store in `services/ml-service/artifacts/` (`uv run mlflow ui --backend-store-uri sqlite:///artifacts/mlflow.db`). The model with the best validation macro-F1 is registered as `resolveiq-complaint-classifier`; its input is a DataFrame with a `text` column.

| Model | Val macro-F1 | Test macro-F1 | Test RBI macro-F1 | Test accuracy |
|---|---|---|---|---|
| a) TF-IDF + logistic regression (C=16) | 0.676 | **0.684** | **0.687** | 0.872 |
| b) MiniLM embeddings + LightGBM | 0.640 | 0.638 | 0.646 | 0.859 |
| c) Groq zero-shot (`qwen/qwen3.8-27b`) | n/a (no training) | *pending* | | |

Test set: 11,146 complaints. The weakest class is "Debt or credit management" (25 test rows, F1 0.10).

**Model (c) is pending.** Groq's free tier allows about 200k tokens a day for this model (~530 complaints), so (c) runs on a fixed, shuffled, stratified **500-row sample** of the same test set, and (a)/(b) are scored on the same 500 rows for a fair comparison. Answers are cached in `artifacts/llm_cache/`, so a run stopped by the daily limit resumes where it left off. It needs `GROQ_API_KEY` in `.env` (optional `GROQ_MODEL`):

```bash
cd services/ml-service && uv run python -m ml_service.llm_eval
```

## Status

Stage 3 (classifier) is done for models (a) and (b); model (c), Groq zero-shot, resumes on its 500-row sample when the free-tier daily quota frees up. Duplicate-detection tuning (200 labelled pairs) is still open.
