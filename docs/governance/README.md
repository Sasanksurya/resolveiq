# Governance

What ResolveIQ's models do, what data they see, who decides, and what can go wrong. Every fact here that comes from code is checked by `scripts/check_governance.py` (run in CI with the pipeline tests via the Stage 8 gate), so the documents can't silently drift from the system.

| Document | Covers |
|---|---|
| [model-card-classifier.md](model-card-classifier.md) | The complaint classifier (registered model v2) |
| [model-card-llm.md](model-card-llm.md) | The LLMs and the prompts they run (prompt card) |
| [data-and-pii.md](data-and-pii.md) | Data sources, PII redaction, storage, notifications |
| [audit-trail.md](audit-trail.md) | What is recorded for every case, and by whom |
| [human-in-the-loop.md](human-in-the-loop.md) | Which decisions only a person can make |
| [risk-register.md](risk-register.md) | Risks, controls, and how each is tested |

ResolveIQ is a portfolio project: the bank, customers and transactions are simulated (Faker, seeded), and the CFPB complaints are public US data used for training and evaluation.
