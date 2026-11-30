# Model card: complaint classifier

| | |
|---|---|
| Name | `resolveiq-complaint-classifier`, **version 2** (MLflow registry) |
| Type | TF-IDF (word 1–2-grams, `min_df=3`, up to 300,000 features) + logistic regression (`C=16`, `class_weight="balanced"`) |
| Task | Complaint text → RBI complaint category (`config/category_map.yaml`), with a probability |
| Training data | Public CFPB complaints, mapped to RBI categories: 52,018 train / 11,146 validation rows (seed 42) |
| Held-out test | macro-F1 **0.684**, RBI-category macro-F1 0.687, accuracy **0.872** (chosen on validation macro-F1, reported on test) |
| Served by | `ml-service` (`/classify`); the image bakes the model in (Stage 7) |
| Pinned by | `config/classifier_model.sha256` (SHA-256 of the published archive) |

## Intended use
Route a bank complaint to an RBI category so the right rules and clauses are retrieved. It is one signal: it never decides money, never replies to a customer, and never closes a case.

## How it is used safely
* **Confidence threshold:** below `CLASSIFIER_CONFIDENCE_THRESHOLD` (default **0.75**), or when keyword signals disagree, the LLM gives a second opinion (prompt `classify_second_opinion`); if that fails, the case goes to a human.
* Input is **redacted** text (see [data-and-pii.md](data-and-pii.md)).
* Mistake type (what went wrong) comes from code keyword rules first; money and dates come from code (`verify.py`, `money.py`), never from a model.

## Limitations
* Trained on US (CFPB) complaints: Indian phrasing, Hinglish and regional languages are under-represented. The golden set includes Hinglish and Telugu-English cases to measure this; the multilingual responsible-AI check is a Stage 8 plan item still open.
* Category boundaries (e.g. card vs digital banking for a UPI-linked card) are fuzzy: macro-F1 0.684 means minority categories are often confused.
* No retraining pipeline yet (planned: Prefect/Airflow, Stage 8 plan item still open).

## Monitoring
Category accuracy and macro-F1 on the 300-case golden set are logged per run to MLflow (`riq-quality`), with a regression alert (`ml_service/quality.py`, rules in `config/quality_rules.yaml`).
