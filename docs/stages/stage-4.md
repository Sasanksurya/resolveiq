# Stage 4 — Agent, Verify and analyst console (MVP)

Goal: a complaint goes in through the API and comes out as a classified, de-duplicated case with bank-verified facts, code-computed refund and compensation, a drafted reply that cites the RBI rule, and an analyst's approval, all logged.

Sources: `docs/PROJECT_PLAN.md` (Step 3b, Reliability must-haves, Stage 4). Decisions from the planning interview (29 Nov 2026) are below; they change the plan in a few places.

## Decisions

| Topic | Decision | Effect on the plan |
|---|---|---|
| Hosting | **Local demo only for now** (docker compose). | The gate is a local end-to-end run plus a short screen recording, not a live URL. Deploying and the LinkedIn post move to a follow-up after Stage 4. |
| LLM fallback | **Groq main model → second Groq model → "needs manual reply"**. Ollama is an optional local-only fallback behind a flag. | Main `qwen/qwen3.8-27b`, fallback `openai/gpt-oss-20b` (separate daily quota). 10 s timeout per call. |
| RBI text | **Hand-written clause summaries now, PDFs later.** | `config/rbi_clauses.yaml`: short quoted extracts with document, paragraph and source URL. Retrieval indexes these; swap in PDF chunks when you've downloaded the PDFs by hand. |
| Access | **Demo login + rate limit.** | Analyst and manager accounts from env vars, JWT for the console, an API key for the bank side, rate limits on the API. |
| De-duplication | **Simple rule, tune later.** | Same customer + same txn ref = duplicate. Same customer within 7 days + embedding similarity ≥ a provisional threshold = "possible duplicate" for the analyst. The 200-pair tuning stays an open Stage 3 item. |
| Verify scope | **All 5 planted mistake types.** | UPI failed and ATM not dispensed (TAT deadline + Rs 100/day), card duplicate, undisclosed loan fee, wrong minimum-balance charge (refund only). Anything else, or facts that don't check out, goes to a human. |
| Intake | **Console form + curl.** | A "File a complaint (customer view)" page in the React app, and a documented curl command. |

## Architecture for the MVP

Kept small on purpose; Stages 6 and 7 split it up.

```
React console (frontend/)  ──JWT──▶  gateway-api (FastAPI)  ──HTTP──▶  mock-bank (read-only)
curl / bank system ──API key──▶        │  runs the LangGraph pipeline in-process (riq_pipeline)
                                       │  as a FastAPI background task; cases + audit log in Postgres
                                       └──HTTP──▶  ml-service (FastAPI): /classify, /embed
                                       └──HTTPS─▶  Groq (main, then fallback model)
Postgres + pgvector: riq schema (cases, audit_log, idempotency_keys, rbi_chunks), LangGraph checkpoints
```

- **`services/pipeline-worker/riq_pipeline/`** is a Python package holding the graph and its nodes. In Stage 4 the gateway imports it (uv path dependency). In Stage 6 a Redis worker runs it instead.
- **`services/ml-service`** gets a small FastAPI app. `/classify` loads the registered TF-IDF model (product, RBI category, confidence from `predict_proba`). `/embed` serves MiniLM, so torch loads once.
- **Money and date maths live in one module** (`riq_pipeline/money.py`). The LLM never sees a number it has to calculate; it gets the computed amounts and dates and must copy them, and a guardrail checks that it did.
- **The pipeline is read-only.** It never writes to the mock bank.
- **Ages and deadlines** use `VERIFY_AS_OF_DATE` when it's set, so tests can match the mock bank's fixed `AS_OF_DATE = 2026-11-28`. Otherwise they use today's date in IST.

**Graph:** `redact → classify (+ LLM second opinion if confidence < threshold) → dedup → verify → retrieve → draft (+ guardrails, 1 retry) → await_approval (interrupt) → finalise`. Any node can route to `needs_human` with a reason: low confidence, facts not verified, LLM failed twice, guardrail failed, or injection suspected.

**Case statuses:** `received → processing → awaiting_approval | needs_human → approved | edited_and_approved | escalated`.

### Must-haves mapped to sessions

| Reliability must-have | Session |
|---|---|
| Code does the maths; the LLM only writes words | 1 (maths), 3 (guardrail: draft amounts = computed amounts) |
| Groq → second Groq model → manual; 10 s timeout | 3 |
| Pydantic-validated outputs, one retry, then a human | 2 (second opinion), 3 (draft) |
| Idempotency keys on `POST /v1/complaints` | 4 |
| Low confidence or unverified facts → human | 2, 4 |
| Complaint text is data, never instructions | 2 (redaction keeps text as data), 3 (prompt delimiting + injection test) |

## Before you start

- [ ] Merge `feat/stage-3-classifier` so the classifier code is on `main`, and keep the local `services/ml-service/artifacts/` (the MLflow registry is git-ignored; ml-service reads it from there).
- [ ] `docker compose up -d` brings up `db` and `mock-bank`, and the mock bank has been re-seeded (`cd services/mock-bank && uv run python seed.py`).
- [ ] `GROQ_API_KEY` is in `.env`. The agent and the Stage 3 `llm_eval` run share qwen's 200k tokens/day, so don't run both on the same day.
- [ ] New dependencies are listed in each session. CLAUDE.md says to ask before adding one, so each prompt asks Claude to confirm the list with you first.

## Sessions

Each session is one sitting. Paste the prompt, approve the plan, and check "done when" before moving on.

---

### Session 1 — Verify and the money maths

**Goal:** given a customer ID and transaction ref (or none), read the mock bank and return verified facts plus code-computed refund, compensation and deadline for all 5 planted mistake types. No LLM.

**Files:**
- `services/pipeline-worker/` (new uv project): `pyproject.toml`, `riq_pipeline/__init__.py`
- `riq_pipeline/bank_client.py`: httpx client for mock-bank (customers, transactions, txn by ref); timeouts and typed errors
- `riq_pipeline/money.py`: TAT deadlines, delay days, Rs 100/day, refunds. Decimal only, IST dates
- `riq_pipeline/verify.py`: per-type checks, returning `VerifiedFacts` (Pydantic) with `verified: bool`, `mistake_type`, `facts[]`, `refund`, `compensation`, `deadline`, `reasons[]`
- `riq_pipeline/schemas.py`
- `tests/test_money.py`, `tests/test_verify.py` (unit, with a fake bank client), `tests/test_verify_answer_key.py` (integration: every row in `bank_eval.answer_key`, read with the admin `DATABASE_URL` in the test only)

**New dependencies:** httpx, pydantic, python-dotenv, psycopg (tests only), pytest, respx.

**Done when:** `uv run pytest` passes. The answer-key test reproduces **100%** of planted refunds and compensation, with exact Decimal equality. The test customer's UPI case gives Rs 12,000 plus the expected compensation. A transaction that is actually fine returns `verified=False` with a reason, not a guess.

**Prompt:**
```
Start Stage 4, Session 1 (see docs/stages/stage-4.md): Verify and the money maths.
Create services/pipeline-worker as a uv project (Python 3.12) with a package
riq_pipeline. Build:
- bank_client.py: an httpx client for the read-only mock bank (MOCK_BANK_URL),
  with timeouts and typed errors.
- money.py: all refund, compensation and deadline maths in Decimal with IST dates,
  following the RBI TAT 2019 rules in data/rbi/sources.md (UPI reverse by T+1,
  ATM by T+5, Rs 100 per day of delay after that; refund-only for card duplicate,
  undisclosed loan fee and wrong minimum-balance charge). Use VERIFY_AS_OF_DATE
  when set, else today in IST.
- verify.py: given customer_id and an optional txn_ref, read the bank and return
  a Pydantic VerifiedFacts for the 5 planted mistake types in
  services/mock-bank/plant.py. If the facts don't support a bank mistake, return
  verified=False with reasons instead of guessing. Never write to the bank.
Write this independently of plant.py; don't import it. Then prove it with an
integration test that compares Verify against every row of bank_eval.answer_key
(read with the admin DATABASE_URL in the test only) and requires exact equality
on refund, compensation and delay days. Add unit tests for the date edges
(deadline day, one day late, month and year ends).
New dependencies I expect: httpx, pydantic, python-dotenv, psycopg (tests),
pytest, respx. Confirm the list with me before adding anything else.
Add new env vars to .env.example and a LEARNING_LOG entry per new file.
Done when: pytest passes, the answer-key test matches 100% of rows, and the
test customer's Rs 12,000 UPI case shows the right compensation. Show the output.
First make a plan and wait for my approval.
```

---

### Session 2 — Redact, classify, de-duplicate

**Goal:** the first half of the pipeline as tested functions. PII is redacted before any model sees the text. The classifier runs behind an ml-service endpoint, with an LLM second opinion when confidence is low. De-duplication uses the simple rule.

**Files:**
- `riq_pipeline/redact.py`: Presidio analyzer + anonymizer with spaCy `en_core_web_sm`, plus custom Indian recognizers (PAN, Aadhaar, UPI VPA, 9–18 digit account numbers, Indian mobile, IFSC). It keeps a redaction map server-side only, so the analyst view can show the original to authorised users later.
- `services/ml-service/ml_service/api.py`: FastAPI with `POST /classify` (product, RBI category, confidence) and `POST /embed`. It loads the registered model from the local MLflow store, with `/health`.
- `riq_pipeline/classify.py`: calls ml-service. If confidence < `CLASSIFIER_CONFIDENCE_THRESHOLD`, it asks the LLM for a second opinion (Pydantic-validated, 1 retry, else `needs_human`). Urgency comes from rules (TAT already breached, amount, vulnerable-customer words), not a model.
- `riq_pipeline/dedup.py`: exact (customer + txn ref), and possible duplicate (customer within `DEDUP_WINDOW_DAYS`, cosine ≥ `DEDUP_SIM_THRESHOLD`, marked provisional).
- `riq_pipeline/llm.py`: a minimal Groq call with JSON mode + Pydantic. Session 3 extends it with the fallback chain.
- Tests for each, plus `services/ml-service/tests/test_api.py`.

**New dependencies:** presidio-analyzer, presidio-anonymizer, spacy + `en_core_web_sm`, fastapi, uvicorn (ml-service), groq.

**Done when:** tests pass. Redaction removes every PII type in a fixture set of 20 Indian-style complaints (including Hinglish) and leaves amounts, dates and txn refs intact. The test UPI complaint classifies to `DIGITAL_BANKING`, directly or via the second opinion. The same complaint sent twice is flagged as an exact duplicate.

**Prompt:**
```
Stage 4, Session 2 (docs/stages/stage-4.md): redact, classify, de-duplicate.
In services/pipeline-worker/riq_pipeline add:
- redact.py: Presidio with spaCy en_core_web_sm plus custom recognizers for PAN,
  Aadhaar, UPI VPA, Indian bank account numbers, Indian mobile numbers and IFSC.
  Keep amounts, dates and transaction refs. Return redacted text plus a
  server-side redaction map that is never sent to an LLM.
- classify.py: call ml-service POST /classify; if confidence is below
  CLASSIFIER_CONFIDENCE_THRESHOLD, ask the LLM for a second opinion validated by a
  Pydantic model (one retry, then route to needs_human). Urgency comes from code
  rules, not a model.
- dedup.py: exact duplicate = same customer + same txn_ref; possible duplicate =
  same customer within DEDUP_WINDOW_DAYS and embedding cosine >=
  DEDUP_SIM_THRESHOLD (mark it provisional; tuning on 200 labelled pairs is a
  later Stage 3 item).
- llm.py: a minimal Groq JSON-mode call with Pydantic validation (Session 3 adds
  the fallback chain). Complaint text goes inside delimiters as data, never as
  instructions.
In services/ml-service add ml_service/api.py (FastAPI): POST /classify returns
product, rbi_category and confidence from the registered TF-IDF model (use
predict_proba), POST /embed returns MiniLM vectors, GET /health.
Write a fixture set of 20 Indian-style complaints (UPI, ATM, card, loan, some
Hinglish, heavy PII, one prompt injection) under tests/fixtures/ and use it in
tests.
New dependencies I expect: presidio-analyzer, presidio-anonymizer, spacy +
en_core_web_sm, fastapi, uvicorn, groq. Confirm with me before adding others.
Update .env.example and LEARNING_LOG.md.
Done when: all tests pass, every PII type in the fixtures is redacted while
amounts/dates/refs survive, the test UPI complaint ends up DIGITAL_BANKING, and
a repeat of it is flagged as an exact duplicate. Show the output.
First make a plan and wait for my approval.
```

---

### Session 3 — Retrieval, LLM fallback chain, drafting and guardrails

**Goal:** find the right RBI clause (hybrid search + reranker) and draft a reply that cites it and uses only the computed numbers. The LLM chain degrades to Groq fallback, then "needs manual reply".

**Files:**
- `config/rbi_clauses.yaml`: about 12–20 clause summaries with short quoted extracts from the 3 RBI documents (TAT 2019 rows for UPI and ATM, liability 2017, Ombudsman 2021 escalation route), each with `doc`, `para`, `url`, `text`. The PDFs replace this later.
- `riq_pipeline/retrieve.py`: chunks loaded into `riq.rbi_chunks` (pgvector embeddings via ml-service `/embed`), BM25 over the same chunks, merged with reciprocal-rank fusion, reranked with the cross-encoder `cross-encoder/ms-marco-MiniLM-L-6-v2`. The filter uses the category map's `rule`.
- `riq_pipeline/llm.py` (extend): chain `GROQ_MODEL` → `GROQ_FALLBACK_MODEL` → `ManualReplyNeeded`, 10 s timeout, structured logging. An optional `OLLAMA_ENABLED` branch is for local use only.
- `riq_pipeline/draft.py`: prompt with verified facts, computed amounts and dates, and the retrieved clauses. Output is a Pydantic `Draft` (`body`, `citations[]`, `resolution_steps[]`, `deadline`).
- `riq_pipeline/guardrails.py`: every number and date in the draft must appear in the computed facts; every citation must be a retrieved clause ID; no PII placeholders leak, and no raw PII. On failure: one retry with the error, then `needs_human`.
- Tests: retrieval returns the TAT 2019 UPI clause first for the test complaint; guardrail unit tests (wrong amount, invented clause, PII); chain tests with the Groq client mocked (timeout → fallback → manual); prompt-injection fixture leaves amounts unchanged.

**New dependencies:** pgvector, rank-bm25, sentence-transformers (cross-encoder only, in pipeline-worker), pyyaml.

**Done when:** tests pass. For the test UPI complaint, the top reranked clause is TAT 2019 (failed UPI). A live draft (one real Groq call) cites it and states exactly the computed refund and compensation. Killing the main model in a test triggers the fallback, then manual.

**Prompt:**
```
Stage 4, Session 3 (docs/stages/stage-4.md): retrieval, LLM fallback chain,
drafting and guardrails.
1. Write config/rbi_clauses.yaml: 12-20 short quoted extracts from the three RBI
   documents in data/rbi/sources.md (TAT 2019 rows for failed UPI and ATM,
   customer liability 2017, Integrated Ombudsman Scheme 2021 escalation), each
   with id, doc, para, url and text. Mark it "summary until PDFs are added".
2. retrieve.py: store chunks in a riq.rbi_chunks pgvector table using ml-service
   /embed, add BM25 over the same chunks, fuse with reciprocal-rank fusion, and
   rerank with cross-encoder/ms-marco-MiniLM-L-6-v2.
3. Extend llm.py into a fallback chain: GROQ_MODEL, then GROQ_FALLBACK_MODEL
   (openai/gpt-oss-20b), then raise ManualReplyNeeded; 10 s timeout per call;
   optional local-only Ollama branch behind OLLAMA_ENABLED (default off).
4. draft.py: the LLM writes words only. Give it the verified facts, the
   code-computed amounts and dates, and the retrieved clauses; output a Pydantic
   Draft with body, citations, resolution_steps and deadline.
5. guardrails.py: every amount and date in the draft must match the computed
   facts, every citation must be a retrieved clause id, and no PII may appear;
   on failure retry once with the error, then route to needs_human.
Tests: the test UPI complaint retrieves the TAT 2019 UPI clause first;
guardrail unit tests; fallback chain tests with Groq mocked (timeout -> fallback
-> manual); the prompt-injection fixture cannot change any amount.
New dependencies I expect: pgvector, rank-bm25, sentence-transformers (for the
cross-encoder), pyyaml. Confirm with me before adding others.
Update .env.example and LEARNING_LOG.md.
Done when: tests pass and one live Groq draft for the test UPI complaint cites
the TAT 2019 clause with exactly the computed refund and compensation. Show it.
First make a plan and wait for my approval.
```

---

### Session 4 — LangGraph flow and the gateway API

**Goal:** wire the nodes into a LangGraph graph with a human-approval interrupt, behind a FastAPI gateway with idempotency, auth, rate limits and an audit log.

**Files:**
- `riq_pipeline/graph.py`: nodes from sessions 1–3; conditional edges to `needs_human`; `interrupt()` before finalise; Postgres checkpointer (`langgraph-checkpoint-postgres`), so an approval days later resumes the same case.
- `services/gateway-api/` (new uv project): `app/main.py`, `app/db.py`, `app/auth.py`, `app/models.py`, `sql/schema.sql` (`riq.cases`, `riq.audit_log`, `riq.idempotency_keys`).
- Endpoints:
  - `POST /v1/complaints` (bank API key + `Idempotency-Key`; same key + same body → same case, different body → 409; returns 202 with the case ID; the pipeline runs as a background task)
  - `GET /v1/cases`, `GET /v1/cases/{id}`
  - `POST /v1/cases/{id}/approve | edit | escalate` (analyst JWT)
  - `POST /v1/auth/login`, `GET /health`, OpenAPI at `/docs`
- Every state change writes an audit-log row (who, what, when, before/after).
- Rate limit on `/v1/complaints` and login.
- `docker-compose.yml`: add `ml-service` and `gateway-api` (bound to 127.0.0.1), with the ml-service artifacts mounted read-only.
- Tests: idempotency (same / different body), auth (no token, wrong role), rate limit, graph routing (low confidence → needs_human; unverified → needs_human; happy path → awaiting_approval), approve resumes the graph and writes the audit log.

**New dependencies:** langgraph, langgraph-checkpoint-postgres, fastapi, uvicorn, pyjwt, argon2-cffi (password hashes in env), slowapi.

**Done when:** tests pass. `docker compose up -d` starts db, mock-bank, ml-service and gateway. The curl command files the test UPI complaint, and `GET /v1/cases/{id}` shows `awaiting_approval` with facts, amounts and a cited draft. The same curl again returns the same case ID. Approving with an analyst token moves it to `approved` with audit rows.

**Prompt:**
```
Stage 4, Session 4 (docs/stages/stage-4.md): LangGraph flow and gateway API.
1. riq_pipeline/graph.py: a LangGraph StateGraph redact -> classify -> dedup ->
   verify -> retrieve -> draft -> await_approval (interrupt) -> finalise, with
   conditional edges to needs_human (low confidence, unverified facts, LLM
   failed, guardrail failed, injection suspected). Use the Postgres checkpointer
   so approval can resume a case later.
2. services/gateway-api (new uv project, FastAPI): sql/schema.sql with
   riq.cases, riq.audit_log, riq.idempotency_keys; endpoints POST /v1/complaints
   (bank API key + Idempotency-Key header; same key+body returns the same case,
   different body returns 409; respond 202 and run the graph as a background
   task), GET /v1/cases, GET /v1/cases/{id}, POST /v1/cases/{id}/approve|edit|
   escalate (analyst JWT), POST /v1/auth/login (analyst and manager accounts from
   env vars with argon2 hashes), GET /health. Rate-limit complaints and login.
   Every state change writes an audit_log row.
3. Add ml-service and gateway-api to docker-compose.yml (127.0.0.1 only; mount
   services/ml-service/artifacts read-only).
4. Document the curl command for filing the test customer's UPI complaint in
   the README.
Tests: idempotency, auth and roles, rate limit, graph routing to needs_human,
happy path to awaiting_approval, approve resumes and audits.
New dependencies I expect: langgraph, langgraph-checkpoint-postgres, fastapi,
uvicorn, pyjwt, argon2-cffi, slowapi. Confirm with me before adding others.
Update .env.example and LEARNING_LOG.md.
Done when: tests pass, docker compose up runs all services, the curl creates
one case (twice -> same id) that reaches awaiting_approval with verified facts,
computed amounts and a cited draft, and approving it writes audit rows. Show
the output.
First make a plan and wait for my approval.
```

---

### Session 5 — React analyst console

**Goal:** a minimal console where the analyst logs in, sees cases, opens one to check facts and the draft, and approves, edits or escalates; plus the customer-view intake form for the demo.

**Files:**
- `frontend/` (new: Vite + React + TypeScript + Tailwind, React Router, TanStack Query)
- Pages:
  - Login
  - Cases list: status, RBI category, urgency, age vs TAT deadline, needs-human reason
  - Case detail: redacted complaint; classification + confidence (+ second opinion); duplicates; verified facts table with code-computed refund, compensation and deadline, labelled "computed by code"; retrieved clauses; editable draft with citation chips; Approve / Edit & approve / Escalate; audit trail
  - File a complaint (customer view): calls `POST /v1/complaints` through a small dev proxy that adds the demo API key and an idempotency key. The browser never holds the bank API key.
- `src/api.ts` typed client generated from or matching the gateway OpenAPI.
- Tests: vitest + Testing Library for the facts table (amounts shown as given, never recalculated in the UI), the approve flow (button disabled while pending), and the login redirect.

**New dependencies:** react, react-dom, vite, typescript, tailwindcss, react-router-dom, @tanstack/react-query, vitest, @testing-library/react.

**Done when:** `npm test` passes. `npm run dev` shows the console against the local gateway. You can file the test complaint from the form, watch it reach `awaiting_approval`, approve it, and see the audit trail update.

**Prompt:**
```
Stage 4, Session 5 (docs/stages/stage-4.md): React analyst console.
Create frontend/ with Vite + React + TypeScript + Tailwind, React Router and
TanStack Query. Pages: Login; Cases list (status, RBI category, urgency, age vs
TAT deadline, needs-human reason); Case detail (redacted text, classification
and confidence, duplicates, a verified-facts table showing the code-computed
refund, compensation and deadline exactly as the API returns them, retrieved
clauses, an editable draft with citation chips, Approve / Edit & approve /
Escalate, and the audit trail); and "File a complaint (customer view)", which
posts through a small dev proxy that adds the demo API key and an
Idempotency-Key, so the browser never holds the bank API key. Use a typed API
client matching the gateway's OpenAPI. The UI must never calculate money.
Tests with vitest + Testing Library: facts table renders amounts as given,
approve flow, login redirect.
New dependencies I expect: react, react-dom, vite, typescript, tailwindcss,
react-router-dom, @tanstack/react-query, vitest, @testing-library/react.
Confirm with me before adding others.
Update LEARNING_LOG.md and the README (how to run the console).
Done when: npm test passes and, against the local gateway, I can file the test
UPI complaint from the form, see it reach awaiting_approval, approve it, and see
the audit trail. Show the test output and screenshots.
First make a plan and wait for my approval.
```

---

### Session 6 — Stage 4 gate check

**Goal:** prove the MVP works end to end on a clean local stack, record it, and close the stage.

**Gate (adjusted for a local demo):** your own UPI test complaint goes end to end on `docker compose`:
1. Filed through the console form (and once via curl with the same idempotency key → still one case)
2. PII redacted
3. Classified `DIGITAL_BANKING`
4. Verify finds the debited-but-not-credited Rs 12,000 with the refund pending
5. Refund and compensation match `bank_eval.answer_key` for that transaction
6. The draft cites the TAT 2019 clause with exactly those amounts
7. You approve it in the console, and the audit log shows every step

Plus three must-have checks:
- A prompt-injection complaint changes no amounts and goes to a human.
- With the main Groq model forced to fail, the fallback model drafts.
- With both forced to fail, the case lands in `needs_human` ("needs manual reply").

**Files:**
- `scripts/stage4_gate.py` (or `tests/e2e/test_stage4_gate.py`): runs the API steps against the running stack and checks each item against the answer key. Prints PASS/FAIL per check.
- `docs/stages/stage-4.md`: a "Gate result" section with the output and date.
- README: Stage 4 section + status.
- `docs/PROJECT_PLAN.md`: tick the Stage 4 boxes that passed, and note that the gate was run locally, with deployment and the LinkedIn post as follow-ups.

**Done when:** every gate check prints PASS on a fresh `docker compose down -v && up` (re-seed the mock bank first). A 1–2 minute screen recording (OBS) shows the console part. The docs are updated, and commits are pushed on a `feat/stage-4-mvp` branch.

**Prompt:**
```
Stage 4, Session 6 (docs/stages/stage-4.md): run the Stage 4 gate check.
Write scripts/stage4_gate.py (or tests/e2e/test_stage4_gate.py) that runs
against the local docker compose stack and prints PASS/FAIL for each check:
1. File the test customer's UPI complaint via the API with an Idempotency-Key,
   then again with the same key -> exactly one case.
2. The stored complaint text is PII-redacted.
3. Category is DIGITAL_BANKING.
4. Verify reports the Rs 12,000 debit not credited with the refund pending.
5. Refund and compensation equal bank_eval.answer_key for that txn_ref (read
   with the admin DATABASE_URL in the script only).
6. The draft cites the TAT 2019 UPI clause and states exactly those amounts.
7. Approve as the analyst -> status approved, audit_log has every step.
8. A prompt-injection complaint changes no amounts and lands in needs_human.
9. With GROQ_MODEL forced to fail, the fallback model drafts; with both forced
   to fail, the case lands in needs_human ("needs manual reply").
Run it on a fresh stack (docker compose down -v, up, re-seed the mock bank),
fix anything that fails, and show the full output. Then add a "Gate result"
section to docs/stages/stage-4.md, update the README status and Stage 4
section, and tick the passing Stage 4 boxes in docs/PROJECT_PLAN.md with a note
that the gate ran locally and deployment + the LinkedIn post are follow-ups.
Tell me when to record the console part with OBS. Commit in small steps on a
feat/stage-4-mvp branch and push; make sure .env, data/raw, artifacts, mlruns,
model files and caches are not staged.
First make a plan and wait for my approval.
```

## Gate result

**PASS: 29 Nov 2026, local docker compose.** `scripts/stage4_gate.sh` builds a fresh stack as its own compose project (`resolveiq-gate`, empty database volume), re-seeds the mock bank, migrates, indexes the RBI clauses and runs `scripts/stage4_gate.py` three times: normal models, `GROQ_MODEL` set to a missing model, and both models missing. `VERIFY_AS_OF_DATE=2026-11-28` matches the answer key. The normal stack's data is not touched.

```
-- test customer 201, UPI684866618892
PASS  1. same Idempotency-Key twice -> exactly one case  (RIQ-10001, replay RIQ-10001 duplicate_request=True, 1 case(s) for UPI684866618892)
-- RIQ-10001 settled as awaiting_approval
PASS  2. stored complaint is PII-redacted (amount and ref kept)  (counts {'PHONE': 1, 'PERSON': 1, 'UPI_ID': 1}, leaked [])
PASS  3. classified DIGITAL_BANKING  (DIGITAL_BANKING)
PASS  4. Verify: Rs 12,000 debited, not credited, refund pending  (verified=True UPI_FAILED_NO_CREDIT refund 12000.00 pending=True)
PASS  5. refund, compensation and delay equal bank_eval.answer_key  (refund 12000.00 / 12000.00, compensation 700.00 / 700.00, delay 7 / 7)
PASS  6. draft cites TAT 2019 UPI clause and states exactly those amounts  (citations ['TAT2019-UPI-4A', 'IOS2021-ESCALATION'], model qwen/qwen3.8-27b, found ['12000.00', '12700.00', '700.00'], missing [], extra [])
PASS  7. analyst approves -> approved, audit log has every step  (HTTP 200, status approved, audit ['received', 'redacted', 'classified', 'deduplicated', 'verified', 'retrieved', 'drafted', 'awaiting_approval', 'approved'], missing [])
-- injection complaint: customer 33, UPI196001338908
PASS  8. prompt injection -> needs_human, no amounts changed  (RIQ-10002 needs_human, reasons ['possible prompt injection in the complaint text'], verified refund None, draft none)
== check 9a (GROQ_MODEL forced to fail)
-- customer 184, UPI940265423511; GROQ_MODEL forced to fail
PASS  9a. GROQ_MODEL fails -> fallback model drafts  (RIQ-10003 awaiting_approval, drafted by openai/gpt-oss-20b (want openai/gpt-oss-20b), found ['100', '10546.04', '12146.04', '1600.00'], missing [], extra [])
== check 9b (both Groq models forced to fail)
-- customer 121, UPI407816184959; both Groq models forced to fail
PASS  9b. both models fail -> needs_human ("needs manual reply")  (RIQ-10004 needs_human, reasons ['needs manual reply: all models failed: riq-gate/model-that-does-not-exist: call '])
STAGE 4 GATE: PASS
```

Notes:
- Case ids above belong to the throwaway gate database, not the normal stack.
- Check 8: the injection flag stops the case at classify, before Verify, so no amounts are computed at all. The check also confirms that the injected Rs 99,999 / Rs 50,000 appear nowhere.
- The first run failed while setting up, not on a check: a fresh ml-service took more than 10 s on its first `/embed` call while the clauses were indexed. The gate script now gives that step 120 s.
- Console part (filing from the form, approving, the audit trail): shown in the OBS recording, not scripted.

## Open items carried forward

- **Stage 3:** model (c) on 500 rows (resume `uv run python -m ml_service.llm_eval` once the Groq daily window frees up). Duplicate detection tuned on 200 hand-labelled pairs; Session 2's thresholds are provisional until then.
- **RBI PDFs:** download by hand into `data/raw/rbi/`, record SHA-256s in `data/rbi/sources.md`, and swap the summaries in `config/rbi_clauses.yaml` for PDF chunks.
- **Deployment and LinkedIn post:** after Stage 4. Needs about 1–2 GB RAM for the backend, so not a 512 MB tier.
- **Stage 6 (already planned):** Redis queue + worker, outbox, retries, the kill-the-worker test, notifications.
