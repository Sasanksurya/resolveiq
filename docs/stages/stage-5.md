# Stage 5 — Evaluation and CI gate

Goal: every change to ResolveIQ is scored against a known-answer golden set, and GitHub Actions blocks a pull request that makes the scores worse. Stage 5 also closes the two open Stage 3 items: model (c) and de-duplication tuning.

Sources: `docs/PROJECT_PLAN.md` ("What you will measure", "Testing without a bank", Stage 5) and "Open items carried forward" in `docs/stages/stage-4.md`.

## Decisions (proposed; confirm before Session 1)

| Topic | Proposal | Why |
|---|---|---|
| Cost | **Free tiers only.** The repo is public, so GitHub Actions minutes and branch protection are free. Groq free tier, local models, no paid eval services. | CLAUDE.md rule. |
| Groq budget | qwen (~200k tokens/day) drafts. **gpt-oss-20b is the judge** and the paraphraser (separate quota, and it isn't the model being graded). Model (c) gets a qwen day of its own. | Two jobs on one day would hit the daily limit. A model shouldn't grade its own drafts. |
| LLM cache | LLM answers are cached by key **(model, prompt hash, input hash)**. If the prompt hasn't changed, a rerun costs 0 tokens. If it has, the cache misses and the calls are made live. | This keeps CI inside the free tier, and a prompt change still gets scored for real. |
| What CI scores | **Every push:** unit and API tests, plus the deterministic scorecard on all 300 golden complaints (no LLM). **When prompts or pipeline code change:** live drafting, RAGAS and the judge on a fixed **30-case subset**. | 300 live drafts a run is about 750k tokens, far over the daily limit. |
| Classifier in CI | The registered TF-IDF model is published as a **GitHub Release asset**. CI downloads it and checks a pinned SHA-256. | The MLflow store is git-ignored, and training in CI would need the 1.4 GB dataset. (Stage 8 adds Hugging Face Hub as well.) |
| Gate rule | Each metric has a **floor** in `eval/thresholds.yaml` and a **tolerance against `eval/baseline.json`**. If either is broken, the build fails. You can only change the baseline in a commit of its own. | A drop is blocked even while the score is still above the floor. |
| Golden labels | Expected answers come from `bank_eval.answer_key` and code, **never from an LLM**. The LLM only rewords the text, and you check a sample by hand. | Labels an LLM produced would grade the LLM against itself. |

## Token budget (qwen free tier, about 200k/day)

| Job | Model | Approx. tokens | When |
|---|---|---|---|
| Model (c), the 492 rows still left of the 500 | qwen | ~190k | Session 1, a day of its own |
| Golden set + pair paraphrases (one-off, cached) | gpt-oss-20b | ~150k | Sessions 2–3 |
| 100 drafts for the "correct rule cited" check | qwen | ~250k | Session 5, spread over 2 days via the cache |
| CI LLM subset (30 drafts + judge) | qwen + gpt-oss | ~75k + ~45k | Only on PRs that change prompts or pipeline code |

## Before you start

- [ ] `main` has Stage 4 merged (done: PR #1), and you're on `feat/stage-5-eval`.
- [ ] The local stack runs, the mock bank is seeded, and `services/ml-service/artifacts/` still holds the registered model.
- [ ] `GROQ_API_KEY` is in `.env`. Add it as a GitHub Actions secret in Session 6.
- [ ] Each session lists its new dependencies. Confirm them before anything is installed.

## Sessions

Each session is one sitting. Paste the prompt, approve the plan, and check "done when" before you move on.

---

### Session 1 — Close Stage 3: model (c), Groq zero-shot

**Goal:** finish the 500-row comparison (8/500 rows are cached now) and fill the empty row in the README table.

**Files:** `ml_service/llm_eval.py` (only to fix anything the run turns up), the README results table, `docs/PROJECT_PLAN.md` (tick Stage 3 classifier).

**New dependencies:** none.

**Done when:** `llm_eval` reports `complete, 500/500`. MLflow has the run. The README shows (a), (b) and (c) on the **same 500 rows**: macro-F1, RBI macro-F1, accuracy, and tokens per complaint. The full-test-set rows for (a)/(b) stay as they are, labelled as a different denominator.

**Prompt:**
```
Stage 5, Session 1 (docs/stages/stage-5.md): close Stage 3 model (c).
Resume `uv run python -m ml_service.llm_eval` in services/ml-service until the
500-row sample is complete (it resumes from artifacts/llm_cache/). Don't use qwen
for anything else today. Then update the README classifier table with (a), (b),
(c) on the same 500 rows (macro-F1, RBI macro-F1, accuracy, tokens/complaint),
keeping the full-test-set rows clearly labelled. Tick the Stage 3 classifier box
in docs/PROJECT_PLAN.md and add a LEARNING_LOG note on what (c) showed.
If the daily limit stops it, tell me the count and stop.
```

---

### Session 2 — The 300-complaint golden set

**Goal:** a versioned set of 300 Indian-style complaints, each with an expected answer the system can't see.

**Files:**
- `eval/golden/build_golden.py`: builds cases from `bank_eval.answer_key` and mock-bank customers. It uses templates, then a gpt-oss-20b paraphrase (cached and committed, so the build can be repeated).
- `eval/golden/golden.jsonl` + `eval/golden/schema.py` (Pydantic): `id`, `customer_id`, `txn_ref`, `text`, `channel`, `language`, `expected` {`rbi_category`, `mistake_type`, `bank_at_fault`, `refund`, `compensation`, `clause_id`, `needs_human`, `duplicate_of`, `pii_values[]`}, and an `llm_subset` flag (30 cases).
- `eval/golden/README.md`: the mix, how it was built, and the hand-check log.
- The mix follows the plan: real bank mistakes (all 5 types), the customer's own mistake (wrong UPI ID), duplicates across channels, vague complaints, Hinglish and Telugu-English, heavy PII, prompt injection.

**New dependencies:** none expected (groq, pydantic and psycopg are already in the workspace).

**Done when:** 300 rows validate against the schema. Counts per type are printed. Every expected amount matches the answer key exactly. You've hand-checked 50 random rows (wording reads as real, label right), with any fixes recorded.

**Prompt:**
```
Stage 5, Session 2 (docs/stages/stage-5.md): build the 300-complaint golden set.
Create eval/golden/ with a Pydantic schema, build_golden.py and golden.jsonl.
Expected labels come only from bank_eval.answer_key and code (admin DATABASE_URL,
build script only), never from an LLM. Use templates, then a cached gpt-oss-20b
paraphrase for wording. Cover the plan's mix: all 5 planted mistake types,
customer's own mistake, cross-channel duplicates, vague, Hinglish/Telugu-English,
heavy PII, prompt injection. Mark a fixed, stratified 30-case llm_subset.
Print counts per type, then give me 50 random rows to hand-check.
New dependencies: none expected; confirm with me before adding any.
Update LEARNING_LOG.md.
First make a plan and wait for my approval.
```

---

### Session 3 — De-duplication tuned on 200 hand-labelled pairs

**Goal:** replace the provisional `DEDUP_SIM_THRESHOLD=0.85` with a threshold chosen to reach **precision ≥ 0.9**, and report the recall that comes with it.

**Files:**
- `eval/dedup/build_pairs.py`: about 150 same-customer pairs from the golden set and the mock bank (the same issue re-filed on another channel or in other words vs. a different transaction of the same type, as hard negatives), plus about 50 real CFPB near-neighbour pairs (same product and issue, high cosine).
- `eval/dedup/label.py`: a terminal labeller. It shows pairs **blind** (no generator label, no score) and saves to `pairs_labelled.csv`.
- `eval/dedup/tune.py`: computes MiniLM cosine through ml-service `/embed`, sweeps thresholds, and outputs a precision/recall table, a bootstrap 95% CI and the chosen threshold.
- `riq_pipeline/dedup.py` + `.env.example`: the new threshold, with "provisional" removed.

**New dependencies:** none expected.

**Done when:** 200 pairs are labelled by you. The tune report shows the chosen threshold with precision ≥ 0.9 (and its CI) and the recall at that threshold. The pipeline uses the threshold, and the dedup tests pass. The README and PROJECT_PLAN have the Stage 3 de-dup box ticked with the measured numbers.

**Prompt:**
```
Stage 5, Session 3 (docs/stages/stage-5.md): tune duplicate detection on 200
hand-labelled pairs. Build ~150 same-customer pairs from the golden set and mock
bank (true re-filings vs hard negatives: same customer, same type, different
txn) and ~50 CFPB near-neighbour pairs. Write a blind terminal labeller (no
generator label or score shown) saving eval/dedup/pairs_labelled.csv. Then
tune.py: cosine via ml-service /embed, threshold sweep, precision/recall table
with bootstrap 95% CI; choose the lowest threshold with precision >= 0.9.
Update DEDUP_SIM_THRESHOLD in dedup.py and .env.example, drop "provisional",
run the pipeline-worker tests, and update README, PROJECT_PLAN and LEARNING_LOG.
New dependencies: none expected; confirm with me before adding any.
First make a plan and wait for my approval.
```

---

### Session 4 — Scorecard (deterministic part)

**Goal:** one command scores all 300 golden complaints through the real graph (real mock bank and classifier, LLM drafting turned off or served from the cache) and writes a JSON + Markdown scorecard.

**Files:**
- `eval/scorecard.py`: runs the graph in-process against the compose services and collects metrics:
  - category accuracy and macro-F1
  - mistakes caught (recall)
  - refund/compensation exact match (Decimal)
  - false blame on the bank
  - duplicate precision/recall
  - injection → needs_human
  - PII leak count
  - retrieval top-1 clause and recall@5
  - share routed to needs_human, and p95 latency per stage
- `eval/llm_cache.py`: the shared cache keyed by (model, prompt hash, input hash), used by drafting and judging. The prompt hash comes from the prompt template text.
- `eval/thresholds.yaml`, `eval/baseline.json` (first measured run), `eval/reports/` (git-ignored except the latest `scorecard.md`).
- `tests/test_scorecard.py`: tests the metric functions on tiny hand-made inputs.

**New dependencies:** none expected.

**Done when:** `uv run python -m eval.scorecard --no-llm` finishes for 300/300, the report is readable, and the baseline is committed. Any failure it uncovers is either fixed or logged as a known gap with a number, not hidden.

**Prompt:**
```
Stage 5, Session 4 (docs/stages/stage-5.md): the deterministic scorecard.
Write eval/scorecard.py that runs every golden complaint through the real
riq_pipeline graph (mock bank + classifier from the compose stack; LLM steps off
or from cache with --no-llm) and reports category accuracy/macro-F1, mistakes
caught, refund and compensation exact match (Decimal), false blame on the bank,
duplicate P/R, injection -> needs_human, PII leaks, retrieval top-1 and
recall@5, needs_human rate and p95 latency per stage, as JSON and Markdown.
Add eval/llm_cache.py keyed by (model, prompt hash, input hash),
eval/thresholds.yaml and a first eval/baseline.json. Unit-test the metric maths.
New dependencies: none expected; confirm with me before adding any.
Update LEARNING_LOG.md. Show the scorecard.
First make a plan and wait for my approval.
```

---

### Session 5 — LLM quality: RAGAS, judge rubric, correct rule cited

**Goal:** score the drafts themselves, and check that the judge agrees with you before CI trusts it.

**Files:**
- `eval/judge.py`: an LLM-as-judge rubric on gpt-oss-20b. It returns a Pydantic-validated `JudgeScore` (1–5 for each of: uses only the given facts, cites the right rule, clear next steps and deadline, tone, no blame on the customer when the bank is at fault), with reasons. Complaint and draft go in as delimited data.
- `eval/faithfulness.py`: RAGAS faithfulness, with Groq as the judge LLM and local MiniLM embeddings. If RAGAS won't run on Groq without paid pieces, we fall back to our own claim-check over the verified facts and clauses, and say so.
- `eval/calibrate_judge.py`: you score 30 drafts by hand (blind), and it reports agreement with the judge (within ±1 and Spearman).
- Correct rule cited: 100 drafts compared with `expected.clause_id`, run over 2 days through the cache.
- `scorecard.py --llm` adds these scores for the `llm_subset`, or `--all-drafts` for the 100-draft check.

**New dependencies:** ragas (plus whatever it pulls in; check the list before installing), langchain-groq if RAGAS needs it.

**Done when:** the judge is within ±1 of your score on ≥ 80% of the 30 calibration drafts (otherwise the rubric is reworded and rechecked). "Correct rule cited" is measured on 100 drafts. The baseline holds the LLM metrics for the 30-case subset.

**Prompt:**
```
Stage 5, Session 5 (docs/stages/stage-5.md): LLM quality metrics.
Add eval/judge.py (gpt-oss-20b judge, Pydantic JudgeScore rubric, complaint and
draft as delimited data), eval/faithfulness.py (RAGAS faithfulness using Groq +
local MiniLM; if it needs a paid service, propose our own claim-check instead),
and eval/calibrate_judge.py (I score 30 drafts blind; report ±1 agreement and
Spearman). Measure "correct rule cited" on 100 drafts, spread over two days via
the LLM cache. Wire --llm into scorecard.py for the 30-case llm_subset and add
the LLM metrics to baseline.json and thresholds.yaml.
New dependencies I expect: ragas (show me what it pulls in first), maybe
langchain-groq. Confirm before adding.
Update LEARNING_LOG.md.
First make a plan and wait for my approval.
```

---

### Session 6 — GitHub Actions: tests and the eval gate

**Goal:** CI runs every test suite and the scorecard, and `main` can't take a PR that fails them.

**Files:**
- `.github/workflows/tests.yml`: a matrix over mock-bank, ml-service, pipeline-worker and gateway-api (uv, Python 3.12, a `pgvector/pgvector:pg17` service container) plus `frontend` (npm test, build, check:bundle). Live-LLM tests stay skipped.
- `.github/workflows/eval.yml`: seeds the mock bank, downloads the classifier Release asset (SHA-256 checked), caches the HF models and the LLM cache, runs `scorecard --no-llm` on every push and PR, and runs `--llm` on the 30-case subset when `riq_pipeline/` (prompts) or `eval/` changes. `eval/compare.py` checks the floors and baseline tolerances, writes the scorecard to the job summary and exits non-zero on a drop.
- `scripts/publish_model.sh`: exports the registered model and uploads it as a Release asset with `gh`.
- Repo settings: the `GROQ_API_KEY` secret, and branch protection on `main` that requires `tests` and `eval` to pass.

**New dependencies:** none (GitHub-hosted actions only: checkout, setup-uv, setup-node, cache).

**Done when:** both workflows go green on this branch's PR. The job summary shows the scorecard. `main` shows the checks as required.

**Prompt:**
```
Stage 5, Session 6 (docs/stages/stage-5.md): GitHub Actions.
Add .github/workflows/tests.yml (matrix: each Python service with uv + Python
3.12 and a pgvector/pgvector:pg17 service; frontend npm test, build,
check:bundle; live LLM tests skipped) and .github/workflows/eval.yml (seed mock
bank, fetch the classifier from a GitHub Release asset with a pinned SHA-256,
cache HF models and the LLM cache, scorecard --no-llm always, --llm on the
30-case subset when riq_pipeline/ or eval/ change). Add eval/compare.py
(floors + baseline tolerance, job summary, non-zero exit on a drop) and
scripts/publish_model.sh. Tell me exactly which repo settings to change
(secret, branch protection) before changing any, then do them with gh once I
agree. Free GitHub-hosted runners only.
Update README and LEARNING_LOG.md.
First make a plan and wait for my approval.
```

---

### Session 7 — Stage 5 gate check

**Gate:** *a pull request with a worse prompt is blocked by CI.* Concretely:

1. A PR to `main` changes only the draft prompt in a plausible-looking way (for example, it drops the instruction to use only the given amounts and to cite a retrieved clause).
2. The `eval` workflow runs the LLM subset live (the prompt hash changed, so the cache misses), and it **fails**, naming the metrics that fell below their floor or tolerance (expected: correct rule cited, judge "uses only given facts", the share of drafts passing guardrails).
3. GitHub shows the PR as **blocked from merging** by the required check.
4. A control PR (a harmless wording change in the README) passes both workflows.
5. On `main` after merge, the full `tests` and `eval` runs are green, and the scorecard is recorded.

**Files:** a "Gate result" section in this file (run links, the failing metrics, a screenshot of the blocked PR), the README status and a "Scorecard" section, `docs/PROJECT_PLAN.md` Stage 3 and Stage 5 boxes ticked.

**Done when:** all 5 points above are true and documented. The bad-prompt PR is closed unmerged, and `feat/stage-5-eval` is merged through its own green PR.

**Prompt:**
```
Stage 5, Session 7 (docs/stages/stage-5.md): run the Stage 5 gate.
Open a PR that only worsens the draft prompt (drop "use only the given amounts"
and "cite a retrieved clause"); confirm the eval workflow fails, names the
metrics that dropped, and that branch protection blocks the merge. Open a
harmless control PR and confirm it passes. Close the bad PR unmerged. Record
run links, failing metrics and a screenshot in a "Gate result" section here,
update README (status + scorecard) and tick Stage 3 and Stage 5 in
docs/PROJECT_PLAN.md. Ask me before opening or closing any PR.
First make a plan and wait for my approval.
```

## Progress

- **Session 1 (done, 1 Dec):** model (c) `complete, 500/500` (overnight script, 30 Nov–1 Dec). Same 500 rows:

  | Model | Macro-F1 | RBI macro-F1 | Accuracy | Tokens/complaint |
  |---|---|---|---|---|
  | a) TF-IDF + LogReg | 0.718 | 0.683 | 0.886 | 0 |
  | b) MiniLM + LightGBM | 0.682 | 0.670 | 0.874 | 0 |
  | c) Groq zero-shot qwen3.8-27b | 0.718 | 0.663 | 0.884 | 385 |

  (c) ties TF-IDF overall but is lower on RBI macro-F1 and costs tokens, so TF-IDF stays in production.
- **Session 2 (built without the LLM, 29 Nov):** `eval/golden/golden.jsonl` has 300 rows and passes `--check`. The schema lives in `eval/riq_eval/golden_schema.py` (not `eval/golden/schema.py`), so the code is a package. Still to do: the gpt-oss-20b paraphrase step (needs Groq) and your hand-check of the 50 rows in `eval/golden/HANDCHECK.md`.
- **Session 3 (done, 30 Nov):** you labelled all 200 pairs (99 dup, 87 not dup, 14 unsure; 150/150 synthetic labels agree with the builder). `dedup_tune` chose **0.81**: precision 0.900 (95% CI 0.75–1.00), recall 0.182. `DEDUP_SIM_THRESHOLD` is now 0.81 in `dedup.py` and `.env.example`, with "provisional" removed. Embedding cosine alone misses most re-filings (5/59 retold, 0/16 other-language pairs caught), so a hybrid rule was added the same day: cosine ≥ 0.81 OR regex facts match (amount + identifier, + date unless missing). Hybrid: precision 0.973, recall 0.727 on all pairs; held-out 50/50 split precision 0.87–0.93, recall 0.86–0.94. Facts are extracted from raw text at intake; identifiers are HMAC-hashed (`DEDUP_HASH_KEY`). New column `riq.cases.dedup_facts` (run `app.migrate`).
- **Session 4 (built; needs one Groq fill, 29 Nov):** `eval/riq_eval/scorecard.py` + `llm_cache.py`, 43 eval tests passing. Decision: LLM second opinions are **cached once** (you chose this over a keyword fallback), because 288/300 golden complaints trigger one. Next: `uv run python -m riq_eval.scorecard --fill --max-live-calls 150` on two Groq days (~191k tokens in all, main model only), then `--write-baseline`. `thresholds.yaml` is set from that first valid run; the floors aren't guessed beforehand. The Session 6 CI plan changes too: the "every push" scorecard replays the committed cache, so it needs no Groq unless the classify prompt changes.
- **Session 6 (CI, built overnight 30 Nov):** `ci.yml` (lint, pytest ×6, frontend, scorecard gate) and `llm-eval.yml` (30-case subset on prompt/pipeline PRs). The classifier is published as the `classifier-v2` release with a pinned SHA-256. The scorecard and LLM jobs skip until the cache and baseline are committed and the `GROQ_API_KEY` secret is added. Branch protection on `main` is not set yet (it's a repo setting you change).

- **Session 4 (done, 1 Dec):** cache filled (valid 300/300 replay, 0 misses); `eval/baseline.json` + `eval/thresholds.yaml` committed; the CI `scorecard` job runs and gates every push.
- **Session 5 (done except calibration, 4 Dec):** `riq_eval/judge.py` (gpt-oss-20b rubric + RAGAS-style faithfulness, no `ragas` package), `scorecard --llm`. On the 30-case subset: 22 drafts, 17 pass guardrails (0.773), expected clause cited 1.0, faithfulness 0.987 (15 drafts; 2 recorded judge errors), judge "uses only given facts" 1.0, "cites the right rule" 0.706. In the baseline with floors. **Open:** the 30-draft human calibration of the judge and the 100-draft "correct rule cited" run.

## Gate result

**Local gate PASS 7/7 (4 Dec 2026, `scripts/stage5_gate.sh`)**; CI on PR #3 all green (incl. `scorecard` and `llm-subset`). Details: [STAGE5_FINISH_REPORT.md](../STAGE5_FINISH_REPORT.md).

| Check | Result |
|---|---|
| 1 eval unit tests (57) | PASS |
| 2 full scorecard valid + gate vs baseline | PASS |
| 3 worse de-dup (`DEDUP_SIM_THRESHOLD=0.5`) blocked: duplicate flags correct 0.955 → 0.448 | PASS |
| 4 changed prompt can't pass unscored (invalid run fails) | PASS |
| 5 baseline holds LLM subset metrics | PASS |
| 6 LLM subset replay valid + gate | PASS |
| 7 model (c) 500/500 | PASS |

Not yet done from Session 7: the GitHub bad-prompt PR blocked by a required check (branch protection skipped by decision; needs ~60k qwen tokens).
