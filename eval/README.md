# ResolveIQ evaluation

Known-answer tests for the whole pipeline (Stage 5). Run everything from this folder with `uv run`. The compose stack (db, mock-bank, ml-service) must be up, the mock bank seeded and the RBI clauses indexed.

| What | Command | Needs Groq? |
|---|---|---|
| Golden set: build / check / hand-check sheet | `uv run python -m riq_eval.build_golden [--check \| --handcheck]` | No |
| De-dup pairs: label, then tune | `uv run python -m riq_eval.dedup_label`, then `uv run python -m riq_eval.dedup_tune` | No |
| Scorecard, replaying cached LLM answers | `uv run python -m riq_eval.scorecard` | No |
| Fill the LLM cache (one-off, main model only) | `uv run python -m riq_eval.scorecard --fill --max-live-calls 150` | **Yes** (~660 tokens per call) |
| Save the baseline (full, valid run only) | `uv run python -m riq_eval.scorecard --write-baseline` | No |
| Scorecard on the fixed 30-case subset (what CI's LLM job runs) | `uv run python -m riq_eval.scorecard --llm-subset` | Only with `--fill` |
| Eval gate: compare a run with the baseline | `uv run python -m riq_eval.compare [--section subset_metrics]` | No |
| Tests | `uv run pytest` | No |

- **Golden set:** [golden/README.md](golden/README.md). **De-dup tuning:** [dedup/README.md](dedup/README.md).
- **LLM cache** (`cache/llm_answers.jsonl`, committed): answers are keyed by model + prompt (system text + schema) + input, so an unchanged prompt replays for free, and a changed prompt misses the cache and is scored live. A run with any cache miss is marked **INVALID** and can't become the baseline.
- **Scorecard outputs** go to `reports/` (git-ignored): `scorecard.md`, `scorecard.json` and `outcomes.jsonl` (one line per case, for digging into failures).
- **This session scores everything up to the draft.** Drafting, RAGAS and the judge are added in Session 5.
