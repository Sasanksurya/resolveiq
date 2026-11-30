# Stage 8 — LLMOps, RAGOps and governance

Goal: every prompt has an ID and a version, every LLM call is traceable to them, quality is tracked run by run with an alert on regressions, and the governance documents describe what the code really does. Plus the Stage 7 leftovers: the Python SDK and the shadow-mode flag.

Sources: `docs/PROJECT_PLAN.md` (Stage 7 leftovers, Stage 8), `docs/stages/stage-7.md`.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| LLM calls | None. Tests and the gate use `LLM_PROVIDER=mock`; live evals stay with the overnight Groq script / CI. | No quota spent. |
| Prompt store | Files in `config/prompts/*.yaml` (id, version, template). A lock file (`config/prompts/prompts.lock.json`) pins each version's SHA-256; a test fails when the text changes without a version bump. | Free, reviewable in pull requests, no new account. |
| Langfuse | **Optional**, off unless `LANGFUSE_ENABLED=1` (plus keys). Without it every call is a structured log line (prompt id/version, model, tokens, latency). | No new account needed for the gate. To use it: sign up for the free Langfuse Hobby plan. |
| Quality tracking | MLflow (already in ml-service) with a SQLite store, experiment `riq-quality`; one run per scorecard / judge / RAGAS report. | Free, local, same tool as the classifier registry. |
| Regression alert | Compare each run with the latest earlier comparable run (same source, same LLM mode); a drop beyond the tolerance in `config/quality_rules.yaml` (shared with the CI eval gate: 2 points for rates, 0 for bad counts) tags the MLflow run `regression=true`, writes `artifacts/alerts/quality-alert-<run>.md` and exits 3, so a cron job or CI step fails loudly. | One rule set for CI and tracking; no email setup needed. |
| SDK | `sdk/python` (package `resolveiq`, httpx only): `complaints.create`, `complaints.status`, `customers.complaints`, `webhooks.verify`. | The bank's developers write one line instead of raw HTTP. |
| Shadow mode | `SHADOW_MODE=1`: the pipeline runs and drafts are logged, but no customer email and no bank webhook is sent (rows recorded as `logged`). | Try new prompts or models on live traffic safely. |
| Gate stack | A throwaway database (`resolveiq_gate8`) on the running compose Postgres, the Stage 8 gateway run locally with uvicorn, the compose mock-bank and ml-service. Compose keeps running. | The Groq script needs the compose DB; the compose gateway runs Stage 6 code. |

## Sessions

### Session 1 — Python SDK + shadow mode *(done 30 Nov)*
`sdk/python/resolveiq` + tests (mocked HTTP) + README example; `SHADOW_MODE` in the outbox sender.
**Done when:** SDK tests pass, including verifying a signature made by the gateway's signer; shadow mode sends nothing in a test.

### Session 2 — Prompt versioning *(done 30 Nov)*
`riq_pipeline/prompts.py` + `config/prompts/`; the draft and second-opinion prompts load from files; every LLM call logs prompt id/version, model, tokens and latency; the case stores the prompt version and model with its draft. CI: a prompt-lock test in the normal test job, and `config/prompts/**` added to the `llm-eval` path filter. `scripts/prompt_change_triggers.py` shows which workflows a set of changed files triggers.
**Done when:** changing a prompt without bumping the version fails a test; a case shows its prompt version.

### Session 3 — Quality tracking in MLflow *(done 30 Nov; RAGAS + judge runners queued, they need live LLM calls)*
`ml_service/quality.py`: log a scorecard (or judge / RAGAS) report as an MLflow run and alert on a drop. `scorecard --mock-llm` for an offline run. RAGAS and the LLM judge need LLM calls: their runners are queued for the live overnight job; the logger already accepts their reports.
**Done when:** a run's metrics are visible in MLflow, and a simulated drop raises an alert.

### Session 4 — Governance *(done 30 Nov)*
`docs/governance/`: model card (classifier + LLM), prompt card, data and PII handling, audit trail, risk register, human-in-the-loop policy. `scripts/check_governance.py` checks the documents against the code (env flags, thresholds, prompt versions, audit actions).
**Done when:** the check passes.

### Session 5 — Gate check *(PASS 30 Nov)*
`scripts/stage8_gate.sh` prints PASS/FAIL:
1. the SDK works against the running gateway (create → status → approve → Resolved)
2. the prompt version is recorded on a case
3. a deliberate prompt change triggers the eval job (and the lock test catches an unversioned change)
4. an MLflow run shows the quality metrics
5. a simulated metric drop raises an alert
6. the governance docs exist and match the code
7. RIQ-10002 unchanged

### Session 6 — Leftovers *(done 30 Nov)*
Classifier promotion gate (`ml_service/promotion.py`, `config/promotion_rules.yaml`); Prefect flow for the RBI re-index with recall@5 in MLflow (`pipelines/rbi_retrieval_flow.py`); Hinglish + Telugu-English checks through classify and fact extraction (`tests/test_multilingual.py`, plus Telugu terms in `signals.py`); Hugging Face upload script (`scripts/publish_hf.sh`, dry run only). Gate extended with checks 7–10.

| Topic | Decision | Why |
|---|---|---|
| Promotion rule | Candidate's test macro-F1 must beat the `champion` alias's; no category's F1 may drop > 0.03. Verdicts tagged on the version; exit 4 on rejection. | An average can rise while a small category collapses. |
| Orchestrator | Prefect 3, local ephemeral API (no Cloud). | Free; retries and task states with no server to run. |
| Recall@5 data | Golden cases that name their clause (83: en, hi-en, te-en), expected category passed in. | Measures retrieval alone. |
| Multilingual | Assert what code owns (keyword category, mistake, amounts, dates, refs, redaction); the mock LLM's category isn't compared. | No live LLM. |
| Hugging Face | `huggingface_hub` from ml-service's venv; `HF_TOKEN` in `.env.example`. | No new dependency, no account yet. |

## Gate result (30 Nov 2026, rerun): **PASS**, 11/11

Run with `scripts/stage8_gate.sh` (evidence: [stage-8-gate.md](stage-8-gate.md)). Compose kept running; no Groq calls; nothing sent.

| # | Check | Result |
|---|---|---|
| 1 | SDK works against the running gateway | PASS |
| 2 | Prompt version recorded on a case | PASS |
| 3 | A deliberate prompt change triggers the eval job | PASS |
| 4 | An MLflow run shows the quality metrics | PASS |
| 5 | A simulated metric drop raises an alert | PASS |
| 6 | Governance docs exist and match the code | PASS |
| 7 | Classifier promotion gate (v3 rejected: macro-F1 +0.053 but Student loan −0.060) | PASS |
| 8 | Prefect retrieval flow: recall@5 1.000, MRR 0.994 on 83 cases, tracked in MLflow | PASS |
| 9 | Multilingual: 101 tests; hi-en 15/15, te-en 15/15 | PASS |
| 10 | Hugging Face upload script (dry run, 21 files staged) | PASS |
| 11 | RIQ-10002 unchanged | PASS |

The gate's quality numbers come from the **mock** LLM, so they check the plumbing, not model quality. Recall@5 is 1.000 because the rule filter leaves few candidates; it becomes a harder test as more circulars are indexed.

Still open: RAGAS and LLM-judge runners (live calls), Prefect flow for the CFPB ingest, service-request categories, the actual Hugging Face upload (needs an account), native-Telugu-script keyword rules.
