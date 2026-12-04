# Stage 5 finish report

Branch `feat/stage-5-finish` · PR [Sasanksurya/resolveiq#3](https://github.com/Sasanksurya/resolveiq/pull/3) (open, **not merged**) · 1–4 Dec 2026

## Summary

| Step | Result |
|---|---|
| 1. Wait for the overnight Groq script | It exited at 18:00 IST on 1 Dec. Model (c) was complete at 500/500; the scorecard cache had 270 answers and 9 misses. |
| 2. Branch from latest `main` | `feat/stage-5-finish` was created from `main` (e75fd82, which includes Stages 6–9). No cached answers were lost: both caches were backed up first, and a valid 300/300 replay on 1 Dec needed 0 live calls. |
| 3. Model (c) numbers | Added to the README, `docs/stages/stage-5.md` and `docs/PROJECT_PLAN.md` (Stage 3 box ticked). |
| 4. Baseline and CI gate | `eval/baseline.json` and `eval/thresholds.yaml` are committed. The CI `scorecard` job now runs and gates every push (green). |
| 5. Session 5: RAGAS-style faithfulness and LLM judge | Done on the 30-case subset: 22/22 drafts cached, 17 graded by the judge. These metrics are now in the baseline, and `llm-subset` CI is green. |
| 6. Stage 5 gate | Local gate **PASS 7/7** (table below). Stage 9 incident drill **PASS 11/11**, with a [postmortem](ops/postmortem-2026-12-01-incident-drill.md). |
| 7. Docs, commits, PR | All committed and pushed to PR #3, and every CI check is green. **Not merged**, as you asked on 3 Dec. |

## Model (c), same 500 test rows

| Model | Macro-F1 | RBI macro-F1 | Accuracy | Tokens/complaint |
|---|---|---|---|---|
| a) TF-IDF + LogReg | **0.718** | **0.683** | **0.886** | 0 |
| b) MiniLM + LightGBM | 0.682 | 0.670 | 0.874 | 0 |
| c) Groq zero-shot qwen3.8-27b | **0.718** | 0.663 | 0.884 | 385 |

Model (c) ties TF-IDF overall but is lower on the RBI categories the pipeline routes on, and it costs tokens. TF-IDF stays in production.

## Scorecard baseline (golden set, 300 cases, 4 Dec)

| Metric | Value | Floor / ceiling |
|---|---|---|
| RBI category accuracy / macro-F1 | 0.764 / 0.803 | 0.72 / 0.75 |
| Routing accuracy | 1.0 | 0.95 |
| Bank mistakes caught | 1.0 | 0.95 |
| Refund + compensation + delay exact | 1.0 | 0.95 |
| False blame on the bank | 0.0 | ≤ 0.02 |
| Exact duplicates caught / duplicate flags correct | 1.0 / 0.955 | 0.95 / 0.85 |
| Possible duplicates flagged | 0.308 | (not floored) |
| Injections sent to a human | 1.0 | 1.0 |
| PII values left after redaction | 0 | 0 |
| Right clause ranked first / retrieved | 0.988 / 1.0 | 0.9 / 0.95 |
| Pipeline errors | 0 | 0 |

**LLM subset (30 cases; 22 reach drafting):**

| Metric | Value | Floor |
|---|---|---|
| Drafts passing guardrails | 0.773 (17/22) | 0.65 |
| Draft cites the expected clause | 1.0 | 0.9 |
| Faithfulness (RAGAS-style, 15 drafts) | 0.987 | 0.9 |
| Judge: uses only given facts | 1.0 | 0.9 |
| Judge: cites the right rule | 0.706 | – |
| Judge: clear next steps | 1.0 | – |
| Judge: tone | 0.965 | – |
| Judge: no blame on the customer | 1.0 | 0.9 |
| Judge: every criterion 4+ | 0.529 | – |
| Judge errors | 2 | ≤ 3 |

Judge scores are averages scaled to 0–1 (score / 5). The judge model is `openai/gpt-oss-20b`, a different model from the drafter, `qwen/qwen3.8-27b`.

## Stage 5 gate (local, `scripts/stage5_gate.sh`, 4 Dec)

| Check | Result | Detail |
|---|---|---|
| 1 eval unit tests | PASS | 57 passed |
| 2 full scorecard valid + gate | PASS | 0 cache misses; EVAL GATE: PASS |
| 3 worse de-dup is blocked | PASS | `DEDUP_SIM_THRESHOLD=0.5` → duplicate flags correct 0.955 → 0.448, below floor 0.85; EVAL GATE: FAIL |
| 4 changed prompt can't pass unscored | PASS | edited second-opinion prompt → cache misses → invalid run; EVAL GATE: FAIL (8) |
| 5 baseline holds LLM subset metrics | PASS | 17 drafts graded, faithfulness 0.987, rule cited 1.0 |
| 6 LLM subset valid + gate | PASS | replay, 0 misses; EVAL GATE: PASS |
| 7 model (c) 500/500 | PASS | 500 cached answers |

**CI on PR #3 (head 738b694):** every check is green: lint, pytest for all 8 suites, frontend, `scorecard` and `llm-subset`.

The first gate run failed check 3. That check used `RETRIEVE_TOP_K=1`, which only cut "right clause retrieved" from 1.0 to 0.988. That drop is inside the 2-point tolerance, so the gate was right to pass it, and the check was a poor test. It now uses a regression that really hurts.

## Stage 9 incident drill (`scripts/incident_drill.sh`, live compose stack)

**PASS 11/11:**
- **Groq off:** the case went to a human in 15 s ("all models failed") and no draft was produced.
- **Groq back:** a checked draft came from the fallback model gpt-oss-20b, because qwen was at its daily limit.
- **Worker `SIGKILL`ed mid-case:** the case resumed from its checkpoint and settled exactly once, about 307 s later (the 300 s queue lease).
- **RIQ-10002:** fingerprint unchanged.

Full timeline and actions: [postmortem-2026-12-01-incident-drill.md](ops/postmortem-2026-12-01-incident-drill.md).

## Decisions made on the way

- **No `ragas` package.** Faithfulness uses RAGAS's own definition (supported claims / all claims, judged by gpt-oss-20b) in `eval/riq_eval/judge.py`. The `ragas` package would pull in langchain and an OpenAI client, which are new dependencies you hadn't approved.
- **Per-minute Groq limits are paced, not avoided.** On a 429 for TPM or OTPM (output tokens per minute), the eval cache waits the time Groq asks for and calls the same model again. It never switches models, so cached answers still come from the production drafter and the chosen judge.
- **Two judge failures are recorded, not skipped** (your choice, 3 Dec). For drafts G083 and G287, Groq rejects gpt-oss's faithfulness answer every time (`json_validate_failed`, empty output). These are cached as judge errors: faithfulness is averaged over 15/17 drafts, the rubric still covers all 17, and `judge_errors` has a ceiling of 3. Quota and network errors are never cached.
- **LLM metrics get a wider tolerance** (`llm_rate_tolerance: 0.10`), because one draft out of about 20 moves a share by about 5 points.
- **Live gateway and worker were rebuilt from `main`** on 1 Dec, with `app.migrate` re-run (idempotent). The running containers were from 30 Nov and had no Stage 9 metrics.

## Left for you

1. **Review and merge PR #3.** CI is green.
2. **Calibrate the judge** (Session 5 "done when"): hand-score 30 drafts blind and check ≥ 80% agreement within ±1. `calibrate_judge.py` isn't written yet. Until then, treat the judge scores as provisional. Note the gap: "cites the right rule" scores 0.71 from the judge, while the code check (expected clause in citations) gives 1.0. The judge may be marking down how the escalation clause is described.
3. **Draft prompt fix:** 5 of the 22 drafts failed the guardrails twice because they cited the escalation clause by its title instead of its id. A `draft_reply` v2 prompt (or showing the escalation clause id more clearly in CLAUSES) should lift `draft_guardrail_pass`. Any prompt change needs about 22 qwen drafts (~60k tokens) to re-score.
4. **"Correct rule cited" on 100 drafts:** measured on the subset only so far (17 accepted drafts). 100 drafts is about 250k qwen tokens, so roughly 2 days of quota.
5. **Session 7 GitHub gate:** a real bad-prompt PR that CI blocks, plus a control PR. This needs your OK and about 60k qwen tokens. Branch protection was skipped, as you asked, so CI can't block a merge yet.
6. **Postmortem actions:**
   - rebuild compose images after each merge
   - shorten worker-crash recovery (lease reclaim, or a lower `QUEUE_LEASE_S`)
   - classify without the LLM when Groq is down
   - drill with the `monitoring` profile on
   - take a fresh backup, because drill cases RIQ-10007…10015 are now in the live DB and the restore drill's row counts will differ
7. **Still open from earlier sessions:** the gpt-oss paraphrase step for the golden set, and your hand-check of 50 rows (`eval/golden/HANDCHECK.md`).
