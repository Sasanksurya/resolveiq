# De-dup threshold tuning

Pairs: 200 · labelled dup 99, not dup 87, unsure 14 (left out), unlabelled 0.
Human vs builder's intended label (synthetic pairs): 150/150 agree.

**Chosen threshold: 0.81**, the lowest with precision ≥ 0.90. Precision 0.900 (bootstrap 95% CI 0.750–1.000), recall 0.182 (TP 18, FP 2, FN 81, TN 85).

Caveat: chosen and measured on the same pairs, so these numbers are optimistic.

| threshold | precision | recall | TP | FP | FN | TN |
|---|---|---|---|---|---|---|
| 0.50 | 0.727 | 0.889 | 88 | 33 | 11 | 54 |
| 0.55 | 0.773 | 0.859 | 85 | 25 | 14 | 62 |
| 0.60 | 0.832 | 0.798 | 79 | 16 | 20 | 71 |
| 0.65 | 0.839 | 0.737 | 73 | 14 | 26 | 73 |
| 0.70 | 0.849 | 0.626 | 62 | 11 | 37 | 76 |
| 0.75 | 0.878 | 0.434 | 43 | 6 | 56 | 81 |
| 0.80 | 0.880 | 0.222 | 22 | 3 | 77 | 84 |
| 0.81 | 0.900 | 0.182 | 18 | 2 | 81 | 85 |
| 0.85 | 0.929 | 0.131 | 13 | 1 | 86 | 86 |
| 0.90 | 1.000 | 0.111 | 11 | 0 | 88 | 87 |
| 0.95 | 1.000 | 0.091 | 9 | 0 | 90 | 87 |

At 0.81, by pair kind:

| kind | TP | FP | FN | TN |
|---|---|---|---|---|
| cfpb_same_company_zip | 13 | 2 | 11 | 10 |
| mistake_vs_wrong_upi_id | 0 | 0 | 0 | 19 |
| same_customer_other_type | 0 | 0 | 0 | 50 |
| same_customer_same_type | 0 | 0 | 0 | 6 |
| same_issue_other_language | 0 | 0 | 16 | 0 |
| same_issue_retold | 5 | 0 | 54 | 0 |

Errors at the chosen threshold (closest calls first):

- P160 cfpb_same_company_zip cosine 0.896, labelled not_dup
- P175 cfpb_same_company_zip cosine 0.846, labelled not_dup
- P056 same_issue_retold cosine 0.810, labelled dup
- P027 same_issue_retold cosine 0.807, labelled dup
- P040 same_issue_retold cosine 0.804, labelled dup
- P074 same_issue_retold cosine 0.803, labelled dup
- P176 cfpb_same_company_zip cosine 0.795, labelled dup
- P011 same_issue_retold cosine 0.791, labelled dup
- P180 cfpb_same_company_zip cosine 0.786, labelled dup
- P174 cfpb_same_company_zip cosine 0.785, labelled dup
- P167 cfpb_same_company_zip cosine 0.781, labelled dup
- P057 same_issue_retold cosine 0.773, labelled dup
- P178 cfpb_same_company_zip cosine 0.773, labelled dup
- P005 same_issue_retold cosine 0.771, labelled dup
- P179 cfpb_same_company_zip cosine 0.770, labelled dup
- P039 same_issue_retold cosine 0.770, labelled dup
- P053 same_issue_retold cosine 0.766, labelled dup
- P037 same_issue_retold cosine 0.764, labelled dup
- P041 same_issue_retold cosine 0.763, labelled dup
- P008 same_issue_retold cosine 0.762, labelled dup
