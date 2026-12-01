# De-duplication tuning (200 hand-labelled pairs)

This tunes the "possible duplicate" rule in `services/pipeline-worker/riq_pipeline/dedup.py`: same customer, within `DEDUP_WINDOW_DAYS`, and either embedding cosine ≥ `DEDUP_SIM_THRESHOLD` **or** a regex facts match (hybrid rule, since 30 Nov). Exact duplicates (same customer + same txn ref) never reach this rule, so no pair shows a txn ref.

## Summary (30 Nov 2026)

- **Labels:** 200 pairs, labelled blind: 99 duplicate, 87 not, 14 unsure (left out). On the 150 synthetic pairs your labels agreed with the builder's intent 150/150.
- **Threshold: 0.81** (was a provisional 0.85): the lowest cosine with precision ≥ 0.90. Cosine alone is precise but misses most re-filings: precision 0.900 (95% CI 0.75–1.00), recall **0.182**. It caught 5 of 59 retold complaints and 0 of 16 told in another language.
- **Hybrid rule at 0.81** (cosine **or** same amount + identifier, + date unless one side has none): precision **0.973** (0.931–1.000), recall **0.727**. Facts alone: precision 1.000, recall 0.586.
- **Held-out check** (threshold chosen on one half, measured on the other, both directions): hybrid precision 0.87–0.93, recall 0.86–0.94; cosine only precision 0.82–1.00, recall 0.14–0.54. These are the honest numbers; the all-pairs ones are optimistic.
- **No false alarms on the hard negatives** at 0.81: 0 flagged out of 50 same-customer/other-type, 6 same-customer/same-type and 19 wrong-UPI-ID pairs. Both false positives are real CFPB pairs (cosine 0.896 and 0.846).
- **What still gets missed** (27 pairs): re-filings retold in different words with no shared amount or identifier, and CFPB pairs, which never match on facts because CFPB masks dates as XX/XX/XXXX.
- **Caveats:** the regex was written knowing the mock bank's phrasing, so facts numbers on synthetic pairs are likely optimistic; 200 pairs gives wide confidence intervals. A re-chosen hybrid threshold of 0.71 would give recall 0.899 at precision 0.908; the pipeline keeps 0.81 to favour precision.

Full numbers: [`tune_report.md`](tune_report.md).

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
