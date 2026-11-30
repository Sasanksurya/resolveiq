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

## Complaint pipeline and gateway API (Stage 4)

`services/gateway-api` takes complaints from a bank's system and runs the LangGraph pipeline in `services/pipeline-worker` (`riq_pipeline`): redact → classify → de-duplicate → verify with the mock bank → retrieve the RBI clause → draft → wait for an analyst. Money, compensation and dates are computed in Python; the LLM only writes the words, and guardrails check every number. Only redacted text is ever stored.

**One-time setup** (after `docker compose up -d db mock-bank` and seeding the mock bank):

1. Add the Stage 4 variables to `.env` (see `.env.example`): `RIQ_APP_DB_USER`, `RIQ_APP_DB_PASSWORD`, `BANK_API_KEY`, `JWT_SECRET` (32+ characters), `ANALYST_USERNAME`, `ANALYST_PASSWORD_HASH`, `CLASSIFIER_MODEL_PATH`, `GROQ_API_KEY`. Make the password hash with the command below and wrap it in **single quotes** in `.env`, because it contains `$` signs.
2. Create the schema, the app role and the checkpoint tables, then index the RBI clauses (ml-service must be running for the index step):

```bash
cd services/gateway-api && uv run python -m app.hash_password
```

```bash
cd services/gateway-api && uv run python -m app.migrate
```

```bash
docker compose up -d --build
```

```bash
cd services/pipeline-worker && ML_SERVICE_URL=http://127.0.0.1:8002 uv run python -m riq_pipeline.index_rbi
```

**File the test customer's UPI complaint** (customer 201 in the seeded mock bank). Sending it again with the same `Idempotency-Key` returns the same case:

```bash
curl -s -X POST http://127.0.0.1:8000/v1/complaints -H "X-API-Key: $BANK_API_KEY" -H "Idempotency-Key: demo-upi-0001" -H "Content-Type: application/json" -d '{"customer_id": 201, "txn_ref": "UPI684866618892", "text": "On 20 Nov 2026 I paid Rs 12,000 by UPI to freshmart.store@okaxis. The amount was debited from my account but the merchant says it was never received. Please reverse it."}'
```

**Log in and read or approve the case** (replace `RIQ-10001` with the id you got back):

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/v1/auth/login -H "Content-Type: application/json" -d '{"username": "analyst", "password": "<your password>"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
```

```bash
curl -s http://127.0.0.1:8000/v1/cases/RIQ-10001 -H "Authorization: Bearer $TOKEN"
```

```bash
curl -s -X POST http://127.0.0.1:8000/v1/cases/RIQ-10001/approve -H "Authorization: Bearer $TOKEN"
```

OpenAPI docs: <http://127.0.0.1:8000/docs>. Ports (all bound to 127.0.0.1): gateway 8000, mock bank 8001, ml-service 8002.

## Analyst console (Stage 4, Session 5)

`frontend/` is a React + TypeScript console: log in, list cases (status, RBI category, urgency, age, RBI deadline), open a case (redacted complaint, classification, verified facts computed by code, retrieved clauses, editable draft, audit trail) and approve, edit or escalate. "File a complaint (customer view)" posts through the dev server, which adds the bank API key server-side; the browser never holds it.

```bash
cd frontend && npm install && npm test
```

```bash
cd frontend && npm run dev
```

Then open <http://127.0.0.1:5173> (gateway on :8000 must be running). After a gateway API change, regenerate the types with `npm run api:types`. After `npm run build`, `npm run check:bundle` fails if any secret from `.env` is in `dist/`.

## Stage 4 gate check

`scripts/stage4_gate.sh` proves the MVP end to end on a fresh, throwaway copy of the stack (compose project `resolveiq-gate`, with its own database volume, so your normal stack's cases are safe). It seeds the mock bank, files the test UPI complaint through the API, and prints PASS/FAIL for idempotency, PII redaction, category, Verify, refund and compensation against the answer key, the draft's citation and amounts, approval and the audit trail, prompt injection, and the Groq fallback chain (by forcing each model to fail).

```bash
docker compose down
```

```bash
scripts/stage4_gate.sh
```

```bash
scripts/stage4_gate.sh down && docker compose up -d
```

The first command stops the normal stack without `-v`, so its data stays. The last one deletes the gate stack and brings the normal one back.

## CI (Stage 5)

GitHub Actions (`.github/workflows/`):
- **`ci.yml`** runs on every push: ruff, pytest for every Python project (against a pgvector Postgres service), and frontend `npm ci`, test and build. Its scorecard job replays the committed LLM cache through the real pipeline and fails on any drop against `eval/baseline.json`. It skips until the cache and the baseline are committed.
- **`llm-eval.yml`** runs only on pull requests that change pipeline or prompt code. It scores the 30-case subset, calling the main Groq model only for cache misses. It needs the `GROQ_API_KEY` repo secret and skips without it.
- The classifier comes from the [`classifier-v2` release](https://github.com/Sasanksurya/resolveiq/releases/tag/classifier-v2). `scripts/fetch_model.sh` downloads it and checks its SHA-256 against `config/classifier_model.sha256`.

## Status

Stage 4 (agent, Verify and analyst console MVP) passed its gate locally on 29 Nov 2026: see "Gate result" in `docs/stages/stage-4.md`. Deployment and the LinkedIn post are follow-ups.

Stage 3 (classifier) is done for models (a) and (b); model (c), Groq zero-shot, resumes on its 500-row sample when the free-tier daily quota frees up. Duplicate detection is **hybrid**, tuned on 200 hand-labelled pairs. A case is a possible duplicate when the embedding cosine is ≥ **0.81** **or** regex-extracted facts match: same amount and identifier (UPI ID, account, card + merchant, loan number, ATM), and the same date unless one complaint gives none. Cosine alone: precision 0.90, recall **0.18**. Hybrid at 0.81: precision **0.97**, recall **0.73**. On a fixed 50/50 split (threshold chosen on one half, measured on the other) the hybrid scores precision 0.87–0.93 and recall 0.86–0.94, vs cosine-only precision 0.82–1.00 and recall 0.14–0.54. Facts come from the raw text at intake; identifiers are stored only as HMAC hashes. Still missed: minimum-balance charges retold in other words (no identifier to match). See [eval/dedup/tune_report.md](eval/dedup/tune_report.md).
