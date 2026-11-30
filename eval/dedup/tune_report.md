# De-dup tuning: cosine and hybrid

Pairs: 200 · labelled dup 99, not dup 87, unsure 14 (left out), unlabelled 0.
Human vs builder's intended label (synthetic pairs): 150/150 agree.

**Hybrid rule** (pipeline): flag when cosine ≥ threshold **OR** the regex facts match (same amount + identifier, and same date unless one complaint has none).

**Chosen threshold: 0.81** (cosine only), the lowest with precision ≥ 0.90. Precision 0.900 (bootstrap 95% CI 0.750–1.000), recall 0.182.

## All 200 pairs (chosen and measured on the same pairs: optimistic)

| rule | threshold | precision (95% CI) | recall | TP / FP / FN / TN |
|---|---|---|---|---|
| cosine only, pipeline 0.81 | 0.81 | 0.900 (0.750–1.000) | 0.182 | 18 / 2 / 81 / 85 |
| facts only | - | 1.000 (1.000–1.000) | 0.586 | 58 / 0 / 41 / 87 |
| **hybrid, pipeline 0.81** | 0.81 | 0.973 (0.931–1.000) | 0.727 | 72 / 2 / 27 / 85 |
| hybrid, threshold re-chosen | 0.71 | 0.908 (0.845–0.960) | 0.899 | 89 / 9 / 10 / 78 |

## Held-out: fixed 50/50 split (seed 2026, stratified by kind)

The threshold is chosen on one half (lowest with precision ≥ 0.90) and measured on the other, in both directions. These are the honest numbers.

| rule | direction | chosen on tune half | held-out precision (95% CI) | held-out recall | TP / FP / FN / TN |
|---|---|---|---|---|---|
| cosine only | A→B | 0.71 | 0.818 (0.679–0.939) | 0.540 | 27 / 6 / 23 / 37 |
| cosine only | B→A | 0.90 | 1.000 (1.000–1.000) | 0.143 | 7 / 0 / 42 / 44 |
| hybrid | A→B | 0.66 | 0.870 (0.774–0.948) | 0.940 | 47 / 7 / 3 / 36 |
| hybrid | B→A | 0.72 | 0.933 (0.854–1.000) | 0.857 | 42 / 3 / 7 / 41 |

## Sweep

| threshold | cosine precision | cosine recall | hybrid precision | hybrid recall |
|---|---|---|---|---|
| 0.50 | 0.727 | 0.889 | 0.746 | 0.980 |
| 0.55 | 0.773 | 0.859 | 0.795 | 0.980 |
| 0.60 | 0.832 | 0.798 | 0.856 | 0.960 |
| 0.65 | 0.839 | 0.737 | 0.870 | 0.949 |
| 0.70 | 0.849 | 0.626 | 0.892 | 0.919 |
| 0.75 | 0.878 | 0.434 | 0.933 | 0.848 |
| 0.80 | 0.880 | 0.222 | 0.961 | 0.737 |
| 0.81 | 0.900 | 0.182 | 0.973 | 0.727 |
| 0.85 | 0.929 | 0.131 | 0.986 | 0.707 |
| 0.90 | 1.000 | 0.111 | 1.000 | 0.697 |
| 0.95 | 1.000 | 0.091 | 1.000 | 0.677 |

## Hybrid at 0.81, by pair kind

| kind | TP | FP | FN | TN | fact matches |
|---|---|---|---|---|---|
| cfpb_same_company_zip | 13 | 2 | 11 | 10 | 0 |
| mistake_vs_wrong_upi_id | 0 | 0 | 0 | 19 | 0 |
| same_customer_other_type | 0 | 0 | 0 | 50 | 0 |
| same_customer_same_type | 0 | 0 | 0 | 6 | 0 |
| same_issue_other_language | 15 | 0 | 1 | 0 | 15 |
| same_issue_retold | 44 | 0 | 15 | 0 | 43 |

## Hybrid errors at 0.81 (closest calls first)

- P160 cfpb_same_company_zip cosine 0.896, facts no match, labelled not_dup
- P175 cfpb_same_company_zip cosine 0.846, facts no match, labelled not_dup
- P074 same_issue_retold cosine 0.803, facts no match, labelled dup
- P176 cfpb_same_company_zip cosine 0.795, facts no match, labelled dup
- P180 cfpb_same_company_zip cosine 0.786, facts no match, labelled dup
- P174 cfpb_same_company_zip cosine 0.785, facts no match, labelled dup
- P167 cfpb_same_company_zip cosine 0.781, facts no match, labelled dup
- P178 cfpb_same_company_zip cosine 0.773, facts no match, labelled dup
- P179 cfpb_same_company_zip cosine 0.770, facts no match, labelled dup
- P039 same_issue_retold cosine 0.770, facts no match, labelled dup
- P070 same_issue_retold cosine 0.760, facts no match, labelled dup
- P020 same_issue_retold cosine 0.758, facts no match, labelled dup
- P028 same_issue_retold cosine 0.757, facts no match, labelled dup
- P171 cfpb_same_company_zip cosine 0.751, facts no match, labelled dup
- P032 same_issue_retold cosine 0.744, facts no match, labelled dup
- P012 same_issue_retold cosine 0.739, facts no match, labelled dup
- P062 same_issue_retold cosine 0.721, facts no match, labelled dup
- P166 cfpb_same_company_zip cosine 0.718, facts no match, labelled dup
- P059 same_issue_retold cosine 0.712, facts no match, labelled dup
- P034 same_issue_retold cosine 0.706, facts no match, labelled dup
- P021 same_issue_retold cosine 0.702, facts no match, labelled dup
- P036 same_issue_retold cosine 0.700, facts no match, labelled dup
- P038 same_issue_retold cosine 0.687, facts no match, labelled dup
- P055 same_issue_retold cosine 0.657, facts no match, labelled dup
- P009 same_issue_other_language cosine 0.632, facts no match, labelled dup
