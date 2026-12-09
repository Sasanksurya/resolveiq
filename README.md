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
| c) Groq zero-shot (`qwen/qwen3.8-27b`) | n/a (no training) | see the 500-row table below | | |

Test set: 11,146 complaints. The weakest class is "Debt or credit management" (25 test rows, F1 0.10).

**Model (c), same 500 rows (1 Dec 2026).** Groq's free tier allows about 200k tokens a day for this model (~530 complaints), so (c) runs on a fixed, shuffled, stratified **500-row sample** of the same test set, and (a)/(b) are scored on the same 500 rows. These numbers are a different denominator from the 11,146-row table above.

| Model (same 500 rows) | Macro-F1 | RBI macro-F1 | Accuracy | Tokens per complaint |
|---|---|---|---|---|
| a) TF-IDF + logistic regression | **0.718** | **0.683** | **0.886** | 0 (local) |
| b) MiniLM + LightGBM | 0.682 | 0.670 | 0.874 | 0 (local) |
| c) Groq zero-shot (`qwen/qwen3.8-27b`) | **0.718** | 0.663 | 0.884 | 385 |

What (c) showed: zero-shot qwen ties TF-IDF on macro-F1 (0.7176 vs 0.7179) and accuracy, but is 0.02 lower on the RBI-category macro-F1 that the pipeline actually routes on, costs ~385 tokens per complaint and is rate-limited. TF-IDF stays the production classifier; the LLM is used only as a second opinion on low-confidence cases. Answers are cached in `artifacts/llm_cache/`, so a run stopped by the daily limit resumes where it left off. It needs `GROQ_API_KEY` in `.env` (optional `GROQ_MODEL`):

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

**Recreate demo case RIQ-10002** (the approved case the gates and the restore drill fingerprint) on a fresh database, with `VERIFY_AS_OF_DATE=2026-11-28` and `GROQ_API_KEY` set. It files the golden case G021 (customer 33, Rs 16,949.82 + Rs 700.00) through the real pipeline, checks the amounts against the answer key and approves it. If RIQ-10002 already exists it is only checked, never changed (`--check` only checks):

```bash
cd services/gateway-api && uv run python -m app.seed_demo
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

All gates run locally on a laptop (kind for Kubernetes); nothing is deployed publicly yet.

| Stage | What | Status | Gate |
|---|---|---|---|
| 1 | Repo, Postgres + pgvector, CFPB data | Done | [PROJECT_PLAN](docs/PROJECT_PLAN.md) |
| 2 | Mock bank, RBI category map | Done | [PROJECT_PLAN](docs/PROJECT_PLAN.md) |
| 3 | Classifier | Done for (a) and (b); (c) finished under Stage 5 | [PROJECT_PLAN](docs/PROJECT_PLAN.md) |
| 4 | Agent, Verify, analyst console (MVP) | Done, PASS | [stage-4.md](docs/stages/stage-4.md) ("Gate result") |
| 5 | Evaluation and CI gate | **Gate PASS 7/7 (local)**, CI scorecard + LLM-subset gates on; judge calibration open | [stage-5.md](docs/stages/stage-5.md), [finish report](docs/STAGE5_FINISH_REPORT.md) |
| 6 | Reliability (queue, retries, fallbacks, dead letters) | Done, PASS | [stage-6-gate.md](docs/stages/stage-6-gate.md) |
| 7 | Kubernetes (kind + Helm, HPA, self-healing) | Done, PASS 7/7 | [stage-7-gate.md](docs/stages/stage-7-gate.md) |
| 8 | LLMOps (prompt versions, quality tracking, promotion gate) | Done, PASS 11/11 | [stage-8-gate.md](docs/stages/stage-8-gate.md) |
| 9 | Monitoring, alerts, backup and restore | Done, PASS 9/9 | [stage-9-gate.md](docs/stages/stage-9-gate.md) |
| – | Public deployment | Laptop demo via Cloudflare quick tunnel ([Live demo](#live-demo-on-your-laptop)); no cloud host | |

The gate LLM calls are mocked (no Groq) in Stages 6–9, so those gates test the plumbing, not draft quality. Draft quality is what Stage 5 will measure.

## Results

**Classifier** (TF-IDF + logistic regression, 11,146-complaint test set): **87% accuracy, 0.68 macro-F1** (0.687 on RBI categories). Full table under "Complaint classifier" above.

**Duplicate detection** is **hybrid**, tuned on 200 hand-labelled pairs. A case is a possible duplicate when the embedding cosine is ≥ **0.81** **or** regex-extracted facts match: same amount and identifier (UPI ID, account, card + merchant, loan number, ATM), and the same date unless one complaint gives none.

| Rule | Pairs | Precision | Recall |
|---|---|---|---|
| Cosine only, 0.81 | all 200 | 0.900 | 0.182 |
| **Hybrid, 0.81** | all 200 | **0.973** | **0.727** |
| Hybrid, held-out 50/50 split (A→B / B→A) | 93 / 93 | 0.870 / 0.933 | 0.940 / 0.857 |
| Cosine only, held-out 50/50 split (A→B / B→A) | 93 / 93 | 0.818 / 1.000 | 0.540 / 0.143 |

The "all 200" rows pick and measure the threshold on the same pairs, so they are optimistic. The held-out rows choose the threshold on one half and measure on the other (14 "unsure" pairs are left out). Facts come from the raw text at intake; identifiers are stored only as HMAC hashes. Still missed: minimum-balance charges retold in other words (no identifier to match). See [eval/dedup/tune_report.md](eval/dedup/tune_report.md).

## Live demo (on your laptop)

A free public demo with no cloud host: the stack runs on your machine and a [Cloudflare quick tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/) (cloudflared from its Docker image, no account) gives it a temporary `https://....trycloudflare.com` address. The stack must already be set up (one-time setup under Stage 4).

```bash
scripts/demo_up.sh      # migrates the database, builds the frontend, starts the stack and the tunnel, prints the public URL
scripts/demo_down.sh    # stops the tunnel and the demo frontend, then puts gateway and worker back on normal settings
```

- **One port is public.** The tunnel points at the nginx frontend, which serves the React app and proxies `/v1/` to the gateway. nginx adds the bank API key on the server, so it never reaches a browser. The gateway, database and mock bank stay on `127.0.0.1`. The URL changes each time you start it, and it only works while your laptop is on.
- **Nothing is sent.** `NOTIFY_MODE=console`, no SMTP variables reach the worker, and customer contacts are made up (`customerN@example.invalid`). The complaint form carries a "Demo - don't enter real data" banner.
- **Capped.** `DEMO_DAILY_CASE_CAP` (default 50) limits new cases plus case-assistant questions per day (India time); past it the API answers 429. The count survives restarts. `/docs` is off.
- **Staff console.** `/login` is reachable through the tunnel too. Only people you give the analyst password to can get in; don't put it in the README.
- `demo_down.sh` recreates only gateway-api and pipeline-worker from `docker-compose.yml` alone, so `DEMO_MODE`, the cap and the console-only notifications end with the demo. The database, Redis, mock bank and ML service are not touched.

## How to run

**Docker Compose** (the full stack; one-time setup is under Stage 4 above):

```bash
docker compose up -d
```

**Helm on kind** (Stage 7; needs Docker, kind, kubectl and Helm). The ingress serves http://riq.localhost:8081:

```bash
scripts/k8s_up.sh                    # kind cluster + ingress-nginx + metrics-server
scripts/k8s_build.sh --load          # build the images and load them into kind
kubectl create namespace resolveiq
scripts/k8s_secret.sh                # Secret from .env (never written to disk)
helm install resolveiq deploy/helm/resolveiq -n resolveiq --wait --wait-for-jobs --timeout 12m
```

Remove it with `helm uninstall resolveiq -n resolveiq` and `kind delete cluster --name resolveiq`.

**Monitoring** (Stage 9; Prometheus, Alertmanager and Grafana, off by default). Grafana is at http://127.0.0.1:3000, Prometheus at :9090, Alertmanager at :9093:

```bash
docker compose --profile monitoring up -d
```

Configs live in [deploy/monitoring/](deploy/monitoring/). Backups: `scripts/backup_db.sh`, and `scripts/restore_drill.sh` restores into a throwaway database.
