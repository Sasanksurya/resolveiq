# De-duplication tuning (200 hand-labelled pairs)

This tunes the "possible duplicate" rule in `services/pipeline-worker/riq_pipeline/dedup.py`: same customer, within `DEDUP_WINDOW_DAYS`, and embedding cosine ≥ `DEDUP_SIM_THRESHOLD`. The current 0.85 is provisional until this is done. Exact duplicates (same customer + same txn ref) never reach this rule, so no pair shows a txn ref.

## Steps

```bash
cd eval && uv run python -m riq_eval.dedup_pairs    # already done: writes pairs.jsonl (needs db + ml-service)
```

```bash
cd eval && uv run python -m riq_eval.dedup_label    # you: label the 200 pairs (resumes; q to stop)
```

```bash
cd eval && uv run python -m riq_eval.dedup_tune     # sweep thresholds, write tune_report.md/.json
```

**The question for each pair:** are these two complaints about the *same incident*, one customer re-filing the same problem? Answer `d` (duplicate), `n` (not), `u` (unsure, left out of tuning), or `s` (skip for now). You never see the intended label, the similarity score or where the pair came from. That's what keeps the labels blind.

## The pairs (`pairs.jsonl`)

| Kind | Pairs | Built as |
|---|---|---|
| `same_issue_retold` | 59 | One planted mistake told twice: another template and/or channel prefix (email, branch, call centre, social) |
| `same_issue_other_language` | 16 | One planted mistake told in English and again in Hinglish or Telugu-English |
| `same_customer_other_type` | 50 | One customer, two different planted mistakes of different types |
| `same_customer_same_type` | 6 | One customer, two different planted mistakes of the *same* type (the hardest negatives; only 6 exist in the mock bank) |
| `mistake_vs_wrong_upi_id` | 19 | One customer: a planted mistake, and a payment they sent to a wrong UPI ID |
| `cfpb_same_company_zip` | 50 | Real CFPB complaints: same company, same 5-digit ZIP, same product, filed within 7 days, different text. 15/15/12/8 picked from cosine bands ≥0.85, 0.70–0.85, 0.55–0.70 and <0.55 |

Synthetic pairs reuse the golden-set templates with values from the mock bank. CFPB narratives come from the public dataset already loaded in `cfpb_complaints` (pinned snapshot, see `docs/data_notes.md`).

## How the threshold is chosen

`dedup_tune` redacts and embeds each text exactly as the pipeline does, sweeps 0.50–0.99, and picks the **lowest threshold with precision ≥ 0.90**. It reports recall at that threshold, a bootstrap 95% interval for precision, a breakdown by pair kind, and how often your labels agreed with the builder's intent. The threshold is chosen and measured on the same pairs, so the numbers are optimistic. The golden-set scorecard gives a second check.

**Hybrid (since 30 Nov):** the tuner also scores the pipeline's hybrid rule: cosine ≥ threshold **or** `riq_pipeline.dedup_facts` finds the same amount + identifier (+ date unless one side has none) in the raw texts. It reports cosine-only, facts-only and hybrid on all pairs, then a **held-out** check on a fixed 50/50 split (seed 2026, stratified by kind): choose the threshold on one half, measure on the other, in both directions. Caveat: the regex was written knowing the mock bank's phrasing, so the facts numbers on synthetic pairs are likely optimistic too. No CFPB pair matched on facts (CFPB masks dates as XX/XX/XXXX).
