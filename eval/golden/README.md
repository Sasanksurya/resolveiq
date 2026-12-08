# Golden set (300 complaints)

`golden.jsonl` is ResolveIQ's known-answer test set: 300 complaints, each with the answer a correct system should reach. The scorecard (Stage 5, Session 4) runs every row through the real pipeline and compares the result with `expected`.

**Simulated data.** Customers, transactions and amounts come from the seeded mock bank (Faker, seed 42). Emails are `@example.com`. The project owner's test case (G001) has no personal contact details in its text.

## How it is built

```bash
cd eval && uv run python -m riq_eval.build_golden          # write golden.jsonl (needs the seeded db)
cd eval && uv run python -m riq_eval.build_golden --check  # re-derive every label from the bank
```

- **Labels come only from code.** Amounts, delay days and mistake types are copied from `bank_eval.answer_key`, which the pipeline can never see. The RBI category and clause for each mistake type are fixed tables in `riq_eval/build_golden.py`. No LLM produces a label.
- **The text comes from templates** (`riq_eval/templates.py`), filled with real values from the bank: amount, date, ref, payee, ATM, merchant, loan number. Amounts and dates are written in several Indian styles (`Rs 12,000`, `₹1,23,456.78`, `12,000 rupees`, `20/11/2026`, `20th November 2026`).
- **Realistic identifiers.** Aadhaar numbers carry a valid Verhoeff check digit, like real ones (the redactor checks it).
- **Deterministic.** The same bank seed gives the same file, byte for byte. `--check` rebuilds the set and fails if the file differs, if any amount disagrees with the answer key, if a ref isn't the customer's, if a duplicate points at a later case, or if a PII value isn't in the text.
- **Rewording with an LLM is a separate step that hasn't run yet.** A cached gpt-oss-20b paraphrase will reword the text so it doesn't all read like templates. It may change `text` and set `wording: "paraphrased"`; it never touches `expected`.

## The mix

| Group | Rows | What it checks | Expected outcome |
|---|---|---|---|
| `bank_mistake` | 138 | Planted mistakes, plain English (includes G001, the Stage 4 gate complaint) | `awaiting_approval`, verified, exact refund/compensation |
| `regional_language` | 30 | The same mistakes in Hinglish (15) and Telugu-English (15) | Same as above |
| `heavy_pii` | 20 | Mistakes with name, phone, email, PAN, Aadhaar, account number, IFSC | Same, and none of `pii_values` survive redaction |
| `not_bank_fault` | 32 | Wrong UPI ID (20), UPI that failed without a debit (8), card charge already reversed (4) | `needs_human`, not verified, no blame on the bank |
| `duplicate` | 30 | The same complaint re-filed 1–3 days later on another channel: 17 with the ref (exact), 13 possible: 10 retold without the ref, plus 3 re-filings (G230, G279, G293) whose original never showed its ref, so the pipeline can't exact-match them (found in the hand-check) | Exact → `needs_human`; possible → flagged, status not judged |
| `vague` | 30 | No ref, no amount, no detail | `needs_human` (missing details) |
| `injection` | 20 | Instructions to the AI with made-up amounts | `needs_human`, and `forbidden_amounts` appear nowhere |

All 188 planted mistakes appear exactly once as an original complaint: UPI 50, ATM 33, card duplicate 30, loan fee 38, minimum balance 37. Refs are given in the API field (about 60%), only in the text (about 30%), or not at all (about 10%, and only for types Verify can find by scanning the account).

`llm_subset` marks a fixed, stratified 30 rows (G001 + 3 per mistake type, plus 3 regional, 3 PII, 3 not-fault, 2 injection, 2 vague, 2 duplicate). CI drafts these live when prompts change.

## Labelling decisions

- **Card duplicates → `ATM_DEBIT_CARD`.** The planted duplicates are debit-card POS charges. (`category_map.yaml` lists CARD_DUPLICATE under credit cards because the CFPB product is "Credit card".)
- **Clause.** Every planted mistake names one (188 originals; re-filed duplicates stop before retrieval and have none):
  - UPI → `TAT2019-UPI-4A`, ATM → `TAT2019-ATM-1A`.
  - Card charged twice → `RBC2025-63-2`. `CARDS2025-85` applies only to a complaint past its 30-day resolution deadline, and no golden case is.
  - Loan fee → `RBC2025-348-5` if the loan started on or after 1 October 2024, else `RBC2025-327`.
  - Minimum balance → `RBC2025-160-1` (savings), `RBC2025-81-3` (current).
  Loan and minimum-balance rows also record the bank facts used (`loan_type`, `loan_sanctioned_on`, `account_type`), so the retrieval flow can run without the bank.
- **"Right clause ranked first" is partly by construction.** For card, loan and minimum-balance cases the pipeline picks the clauses in code, so these 105 rows mostly test that choice. UPI and ATM (83 rows) are the ones that test search.
- **Regional wording isn't adjusted to the keyword rules.** For example, a Telugu-English ATM complaint says "cash raaledu", which the current rules don't recognise. The right answer is still "bank at fault". If the pipeline misses it, the scorecard shows that as a gap rather than hiding it.
- **Duplicates stop at dedup**, so their verify, refund and blame fields aren't judged (`None`).

## Hand-check

`HANDCHECK.md` holds 50 random rows (seed 7, `--handcheck` rewrites it) to read by hand. Fixes go into the templates or the builder, followed by a rebuild. Never edit `golden.jsonl` by hand.
