# Stage 8 gate result

Run: 30 Nov 2026 11:38 (laptop clock, UTC), `scripts/stage8_gate.sh`. Compose kept running; throwaway DB `resolveiq_gate8`; LLM mocked (no Groq); SHADOW_MODE=1.

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | SDK works against the running gateway | PASS | create → RIQ-10001 (idempotent retry → same case); status 'In progress' → approved → 'Resolved' with messages ['Registered', 'In progress', 'Resolved']; customers.complaints(201) lists it; webhooks.verify accepts the gateway's signature |
| 2 | prompt version recorded on a case | PASS | RIQ-10001: draft.prompt = draft_reply@v1, model mock-llm, tokens in/out 881/183 (estimated); also in the audit row 'drafted' and the llm_call log line |
| 3 | a deliberate prompt change triggers the eval job | PASS | in a scratch worktree: text changed without a version bump → lock test fails (draft_reply@v1: the text changed but the version did not; bu…); bumped to v2 + locked → passes; the commit touches ['config/prompts/draft_reply.md', 'config/prompts/prompts.lock.json'] → ci.yml RUNS, llm-eval.yml RUNS |
| 4 | an MLflow run shows the quality metrics | PASS | 2 runs in experiment riq-quality (34 metrics each, e.g. category_accuracy 1.000, mistakes_caught 0.950); params: source, llm=mock, prompt versions, git commit |
| 5 | a simulated metric drop raises an alert | PASS | category_accuracy lowered by 0.15 → exit 3, 'QUALITY ALERT' printed, run tagged regression=true, alert file quality-alert-c865e505.md |
| 6 | governance docs exist and match the code | PASS | 7 code-vs-doc checks pass (prompt versions, PII entities, audit actions, roles, flags, model version) |
| 7 | RIQ-10002 unchanged | PASS | md5 of the case row + audit rows identical |

**Gate: PASS** (7/7). RIQ-10002 fingerprint before `4608c6548edd5568f6e9f3e5…`, after `4608c6548edd5568f6e9f3e5…`.
