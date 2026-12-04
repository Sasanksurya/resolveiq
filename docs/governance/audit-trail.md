# Audit trail

Every case has an append-only history in `riq.audit_log` (`case_id`, `actor`, `action`, `before`, `after`, `at`). The app role can only `SELECT` and `INSERT` there (`UPDATE`, `DELETE`, `TRUNCATE` revoked), so history can't be rewritten by the application.

## Actors
* `bank:<client>`: the bank's system that filed the complaint (API key).
* `system`: the pipeline.
* an analyst or manager username: a human decision (JWT login).

## Actions recorded

| Action | Written when | Notable fields |
|---|---|---|
| `received` | the bank files a complaint | customer id, txn ref, redaction counts |
| `redacted` | PII removed | counts only |
| `classified` | category decided | source (model or llm), confidence, second-opinion prompt version |
| `deduplicated` | compared with earlier cases | match reason (similarity or facts) |
| `verified` / `verify_failed` | facts checked against the bank | refund, compensation, deadlines (computed by code) |
| `retrieved` | RBI clauses found | clause ids |
| `drafted` | reply drafted (or sent to a human) | model, **prompt version**, tokens, guardrail errors |
| `awaiting_approval` / `needs_human` | the pipeline paused for a person | reasons for a human |
| `pipeline_failed` | a job was dead-lettered | reason |
| `approved` | a person approved the draft | decision: who (actor), when |
| `edited_and_approved` | a person edited and approved | who, when, body length (the body itself is in `final_reply`) |
| `escalated` | a person escalated | who, new level, note |
| `sent_to_checker` | over the maker-checker limit | maker, action |
| `returned` | the checker sent it back | who, reason |
| `assistant_asked` | someone asked the case assistant | redacted question, refused, answered by |

Also recorded outside the audit log: the outbox (`riq.outbox`: each message, webhook and status update with attempts and last error), the queue's dead-letter list, and one `llm_call` log line per LLM attempt.

## How to read it
`GET /v1/cases/{case_id}` (analyst login) returns the case with its full audit list; the console shows it on the case page.
