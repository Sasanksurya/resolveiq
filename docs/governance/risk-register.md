# Risk register

Likelihood and impact: L(ow) / M(edium) / H(igh). "Tested by" names the check that proves the control works.

| # | Risk | L | I | Control | Tested by |
|---|---|---|---|---|---|
| R1 | LLM states a wrong amount or date | M | H | Code computes all money/dates; guardrails reject any other number; human approval | `test_guardrails.py`, Stage 4 gate |
| R2 | Prompt injection in a complaint changes the reply | M | H | Complaint delimited as data; injection phrases flagged by code → human; amounts from code | Stage 4 + Stage 6 gates (scripted-to-obey mock) |
| R3 | Customer PII leaks to an LLM, log or store | M | H | Presidio redaction before any model; counts not values; HMAC-hashed identifiers; no text in alerts | `test_redact.py`, scorecard `pii_values_leaked` |
| R4 | Message sent to the wrong person | L | H | `NOTIFY_MODE`, `ALLOWED_EMAILS` allowlist, `SHADOW_MODE`, address looked up at send time | `test_stage6.py`, `test_stage7.py` |
| R5 | Classifier misroutes a complaint | H | M | Confidence threshold + LLM second opinion + human; per-run accuracy tracking with alert | scorecard + `ml_service/quality.py` |
| R6 | A prompt change silently makes replies worse | M | M | Versioned prompts + lock test; `llm-eval` CI on prompt changes; shadow mode | `test_prompts.py`, `test_prompt_triggers.py` |
| R7 | Quality drifts over time unnoticed | M | M | Every scorecard run logged to MLflow; regression alert (exit 3, alert file) | `test_quality.py`, Stage 8 gate |
| R8 | Groq down or quota exhausted | H | M | Fallback model, circuit breakers, optional Ollama, then a human | Stage 6 gate |
| R9 | A case processed twice / lost in a crash | L | H | Idempotency keys, queue leases + done marker, transactional outbox, checkpoints | Stage 6 + Stage 7 gates |
| R10 | Forged or replayed webhook | L | M | HMAC-SHA256 signature over timestamp + body, 5-minute window | `test_webhooks.py`, SDK tests |
| R11 | Audit history altered | L | H | App role cannot UPDATE/DELETE the audit log | `sql/schema.sql` grants |
| R12 | Model trained on US data underperforms on Indian/Hinglish text | H | M | Golden set includes Hinglish/Telugu-English; human review; multilingual check planned | scorecard `by_group` (partial) |
| R13 | Secrets committed or exposed | L | H | `.env` gitignored; Kubernetes Secret from `.env`; no secrets in logs | `.gitignore`, `k8s_secret.sh` |
