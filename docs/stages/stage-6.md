# Stage 6 — Reliability and notifications

Goal: ResolveIQ stays correct when its dependencies fail. Each complaint is processed exactly once, from a queue that survives a crash. An approved reply reaches the customer, but in test mode only addresses on the allowlist.

Sources: `docs/PROJECT_PLAN.md` ("Reliability", "Failure tests that prove it", "How the customer gets the reply", Stage 6).

## Decisions (made overnight 30 Nov, while you were asleep; change any of them)

| Topic | Decision | Why |
|---|---|---|
| Messaging channels | **Email (Gmail SMTP) + Telegram** now. WhatsApp moves to a stretch item. | You asked for Telegram. It's free, with no Meta business verification or templates. The plan's WhatsApp test number can be added later as another sender. |
| Default sender | **Console** (logs only). `NOTIFY_MODE=test` sends only to `ALLOWED_EMAILS` / `TELEGRAM_ALLOWED_CHAT_IDS`; `live` has no allowlist. | Nothing leaves the machine without your credentials and an explicit mode. |
| Queue | **Redis lists + sorted sets** (`redis-py`), no Celery/RQ. Lease + reclaim for crashed workers, retries with exponential backoff, a dead-letter list after `QUEUE_MAX_ATTEMPTS`. | It's small enough to read in one sitting, and every failure path is visible and tested. |
| Exactly-once | **Idempotency key on enqueue** (the same key returns the same job) **+ a done marker per job** (a redelivered job that already finished is acknowledged and skipped). The API-level `Idempotency-Key` from Stage 4 stays. | A retry from the bank, a crash after the work but before the ack, and a reclaimed lease all end with one case processed once. |
| LLM resilience | Each model in the chain (`GROQ_MODEL` → `GROQ_FALLBACK_MODEL` → Ollama when `OLLAMA_ENABLED=1`) sits behind a **circuit breaker**. After `LLM_BREAKER_FAILURES` failures in a row it is skipped for `LLM_BREAKER_RESET_S` seconds, then tried once (half-open). | When Groq is down, cases skip straight to the next model instead of waiting 2 × 10 s per call. |
| Bank calls | `RetryingBank`: up to 3 tries with jittered backoff on `BankUnavailable` only. | Temporary blips get retried; real "not found" answers are never retried. |
| Tests | Fake Redis (`fakeredis`) for unit tests, real Redis for one integration test, mocked SMTP and Telegram. All LLM calls mocked. | Free, fast, and no messages sent from tests. |

## Sessions

### Session 1 — Reliability layer *(built overnight)*
`riq_pipeline/reliability.py`: `RetryPolicy` + `retry()` (exponential backoff with full jitter), `CircuitBreaker` (closed → open → half-open), `call_with_timeout()`, `BreakerLLM`, `RetryingBank`. `LLMChain.from_env()` wraps every model in a breaker; the gateway wraps the bank client.
**Done when:** unit tests cover backoff timing, breaker state changes, skipping an open model, and retrying only temporary bank errors.

### Session 2 — Redis job queue and dead-letter queue *(built overnight)*
`riq_pipeline/jobqueue.py` (`JobQueue`, `Worker`) and a `redis` service in `docker-compose.yml` (127.0.0.1:6379).
**Done when:** tests show enqueue idempotency, lease expiry + reclaim, retry with backoff, dead-lettering after the last attempt, requeue from the dead list, and a done job never running twice.

### Session 3 — Run the pipeline from the queue
The gateway's `POST /v1/complaints` enqueues `{case_id}` instead of using a background task. A `pipeline-worker` process (compose service) reserves jobs and runs the graph with the Postgres checkpointer, renewing its lease while it works. **Failure test 4:** kill the worker mid-case (`docker compose kill`), start it again, and the case resumes from its checkpoint and finishes once.

### Session 4 — Notification service + outbox
`services/notification-service` *(senders built overnight: console, Gmail SMTP, Telegram, allowlist)*. To add: an `outbox` table written in the same transaction as the analyst's approval, and a sender loop that marks each row sent or failed, retries with backoff, then dead-letters. Status messages for Registered / In progress / Resolved. Telegram and SMS-style messages carry a short text and the case id, never account numbers.
**Done when:** approving a case writes one outbox row; a crash between saving and sending neither loses nor doubles the message.

### Session 5 — Bank webhook with retries
The approved reply goes back to the bank's complaint system through a webhook call (to the mock bank). **Failure test 5:** make the webhook fail; it retries with growing waits and then lands in the dead-letter (failed items) list, visible in the console.

### Session 6 — Customer "My complaints" page
A React page where the test customer sees their cases, status messages and a simulated SMS inbox (the plan's free stand-in for SMS).

### Session 7 — Stage 6 gate check
`scripts/stage6_gate.sh` on a throwaway stack (like Stage 4's). It prints PASS/FAIL for each check:
1. **Groq off:** with both Groq models forced to fail and `OLLAMA_ENABLED=1`, Ollama drafts the reply; with all of them failing, the case is `needs_human`.
2. **Same complaint twice:** two posts with the same `Idempotency-Key`, plus a duplicate queue delivery, give one case processed once.
3. **Prompt injection:** no amounts change, and the case goes to a human (the Stage 4 check, rerun through the queue).
4. **Kill the worker mid-case:** the case resumes and finishes once.
5. **Bank webhook down:** retries are logged, then the item is on the failed list.
6. **Delivery:** the approved test UPI reply arrives in your Gmail and your Telegram chat (`NOTIFY_MODE=test`, allowlisted).

**Gate:** all six print PASS, the result is recorded in this file, and the stage boxes are ticked in `docs/PROJECT_PLAN.md`.

## Before you start Session 3

- [ ] Fill in `.env`: `REDIS_URL`; for delivery `SMTP_USER`, `SMTP_APP_PASSWORD` (a Gmail App Password), `TELEGRAM_BOT_TOKEN` (from @BotFather), `TELEGRAM_ALLOWED_CHAT_IDS` (your chat id), `ALLOWED_EMAILS`.
- [ ] `docker compose up -d redis`.
- [ ] Stage 5 merged, or this branch rebased on it.
