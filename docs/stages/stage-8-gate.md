# Stage 8 gate result

Run: 08 Dec 2026 13:20 (laptop clock, UTC), `scripts/stage8_gate.sh`. Compose kept running; throwaway DB `resolveiq_gate8`; LLM mocked (no Groq); SHADOW_MODE=1.

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | SDK works against the running gateway | PASS | create → RIQ-10001 (idempotent retry → same case); status 'In progress' → maker → checker approved → 'Resolved' with messages ['Registered', 'In progress', 'Resolved']; customers.complaints(201) lists it; webhooks.verify accepts the gateway's signature |
| 2 | prompt version recorded on a case | PASS | RIQ-10001: draft.prompt = draft_reply@v1, model mock-llm, tokens in/out 1016/170 (estimated); also in the audit row 'drafted' and the llm_call log line |
| 3 | a deliberate prompt change triggers the eval job | PASS | in a scratch worktree: text changed without a version bump → lock test fails (draft_reply@v1: the text changed but the version did not; bu…); bumped to v2 + locked → passes; the commit touches ['config/prompts/draft_reply.md', 'config/prompts/prompts.lock.json'] → ci.yml RUNS, llm-eval.yml RUNS |
| 4 | an MLflow run shows the quality metrics | PASS | 2 runs in experiment riq-quality (34 metrics each, e.g. category_accuracy 1.000, mistakes_caught 0.950); params: source, llm=mock, prompt versions, git commit |
| 5 | a simulated metric drop raises an alert | PASS | category_accuracy lowered by 0.15 → exit 3, 'QUALITY ALERT' printed, run tagged regression=true, alert file quality-alert-b044571b.md |
| 6 | governance docs exist and match the code | PASS | 7 code-vs-doc checks pass (prompt versions, PII entities, audit actions, roles, flags, model version) |
| 7 | classifier promotion gate (macro-F1 up, no category drops > threshold) | PASS | scratch registry, real CLI `ml_service.promotion check`: v1 promoted (no champion); v2 promoted (test_macro_f1 0.7711 -> 0.8829 (+0.1118)); v3 REJECTED (exit 4) although macro-F1 rose: test_macro_f1 0.8829 -> 0.9359 (+0.0530); Student loan F1 0.8833 -> 0.8235 (drop 0.0598 > 0.03); alias champion stays on v2; verdicts tagged on each version |
| 8 | Prefect retrieval flow tracks recall@5 in MLflow | PASS | flow rbi-retrieval (local Prefect, 6 tasks) ran twice with ml-service embeddings + reranker: recall@5 1.000, MRR 0.986 on 83 golden cases (en 1.00, hi-en 1.00, te-en 1.00); runs in MLflow experiment riq-retrieval, the 2nd compared with the 1st (regression=false) |
| 9 | multilingual: Hinglish + Telugu-English through classify and fact extraction | PASS | tests/test_multilingual.py: 101 passed in 2.65s (golden hi-en + te-en cases, ML down and ML disagreeing, mock LLM; amounts, dates, refs, PII redaction; hand-written + Telugu-script cases); keyword category + mistake: hi-en 15/15, te-en 15/15 |
| 10 | Hugging Face upload script ready (dry run) | PASS | scripts/publish_hf.sh --dry-run staged 21 files: model card + MLflow model + SHA-256 pin, dataset card + golden.jsonl; HF_TOKEN in .env.example. Not uploaded (no HF account yet) |
| 11 | RIQ-10002 unchanged | PASS | md5 of the case row + audit rows identical |

**Gate: PASS** (11/11). RIQ-10002 fingerprint before `7bf031f8f547e76ccb1b9d8b…`, after `7bf031f8f547e76ccb1b9d8b…`.
