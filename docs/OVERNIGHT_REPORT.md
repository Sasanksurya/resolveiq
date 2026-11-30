# Overnight report: 30 Nov 2026 (03:45–11:00 IST, unattended)

## Job A: Groq auto-resume

- `scripts/overnight_groq.sh` started at 03:45 IST (`setsid nohup`, log `~/overnight_groq.log`). It retries every 45 minutes and stops at 11:00 IST. Step 1 is model (c) until 500/500; step 2 is `scorecard --fill --max-live-calls 150` until a valid run.
- Jobs B and C made **no Groq calls**, so the script had the whole quota.
- **Progress:** see "Groq progress at the end" below.

## Job B: Stage 5 Session 6, CI (`feat/stage-5-eval`, pushed)

- `.github/workflows/ci.yml` runs on every push: ruff, a pytest matrix (mock-bank, ml-service, pipeline-worker, gateway-api, pipelines, eval) against a `pgvector/pgvector:pg17` service, and frontend `npm ci` + test + build. A **scorecard + eval gate** job replays the committed LLM cache and runs `riq_eval.compare` against `eval/baseline.json`. It **skips with a notice** until the cache and baseline are committed.
- `.github/workflows/llm-eval.yml` runs only on pull requests touching `riq_pipeline/`, `eval/riq_eval/` or the two config YAMLs. It scores the 30-case subset (cache first, at most 60 live calls) and **skips cleanly** without the `GROQ_API_KEY` secret or a baseline with `subset_metrics`.
- **Classifier:** published as the GitHub Release [`classifier-v2`](https://github.com/Sasanksurya/resolveiq/releases/tag/classifier-v2) (19 MB; `gh` was already logged in with the `repo` scope, so you didn't need to do anything). `scripts/fetch_model.sh` downloads it over plain HTTPS and checks the SHA-256 pinned in `config/classifier_model.sha256`. I tested it both ways: the right hash unpacks, a wrong hash exits 1. `scripts/publish_model.sh` re-publishes it, and `scripts/ci_stack.sh` starts mock-bank and ml-service on a CI runner without Docker.
- **New:** `ruff.toml` (lint findings fixed: import order, `datetime.UTC`, one lambda capturing a loop variable in `verify.py`), `eval/riq_eval/compare.py` (the gate: a 2-point tolerance on rates, zero on leak/error counts, optional floors in `thresholds.yaml`), and `scorecard --llm-subset` (the baseline now also stores `subset_metrics`).
- **Local run:** ruff clean. pytest: mock-bank 50, ml-service 85, pipeline-worker 249 (+2 skipped), gateway 22, pipelines 26, eval 45. Frontend 9 tests and build OK.
- **GitHub Actions:** the first run was **green on the first attempt** (all 9 jobs: [run 46317438171](https://github.com/Sasanksurya/resolveiq/actions/runs/46317438171)). The scorecard job skipped as designed.
- **Not tested end to end:** `ci_stack.sh` and the scorecard job's full path can't run in CI until the cache is filled. Locally, ports 8001/8002 belong to your running stack, so I didn't start a second copy.

## Job C: Stage 6 groundwork (`feat/stage-6-reliability`, from `feat/stage-5-eval`, pushed)

Built in a separate worktree (`~/projects/resolveiq-stage6`), so the Groq script's checkout was never touched.

- `docs/stages/stage-6.md`: 7 sessions ending in a 6-check gate (Groq off → Ollama, same complaint twice, injection, kill the worker, webhook down → failed list, real delivery to Gmail and Telegram). Sessions 1, 2 and the sender part of 4 were built tonight.
- **Reliability** (`riq_pipeline/reliability.py`): retry with exponential backoff and full jitter, a circuit breaker (closed/open/half-open), `call_with_timeout`, `BreakerLLM` (wired into `LLMChain.from_env()` for Groq → Groq fallback → Ollama) and `RetryingBank` (retries `BankUnavailable` only, wired into the gateway).
- **Queue** (`riq_pipeline/jobqueue.py`): Redis ready / processing + lease / delayed retries / **dead-letter list**, an idempotency key on enqueue, and done markers, so a complaint is never processed twice. There's a `Worker` and a `redis` service in `docker-compose.yml`. **Not yet wired into the gateway**; that's Session 3 in the plan.
- **Notifications** (`services/notification-service`, new uv project `riq-notify`): `ConsoleSender` (default, logs only), `SmtpEmailSender` (Gmail STARTTLS), `TelegramSender` (Bot API), and `AllowlistSender` for `NOTIFY_MODE=test`. It retries transient failures, and credentials never appear in logs or reprs. CLI: `uv run python -m riq_notify.send ...`.
- **Tests (all mocked, no Groq, nothing sent):** pipeline-worker 271 passed + 3 skipped (22 new), gateway 22, notification-service 15. The real-Redis integration test passed against a throwaway container (removed afterwards; your stack wasn't touched).
- **New dependencies** (all free/open-source; you'd asked me to decide on my own tonight): `redis` (pipeline-worker), `fakeredis` (dev). The notification service uses only httpx, pydantic and python-dotenv, which the repo already had.
- The new variable names (no values) are in `.env.example`: `SMTP_FROM`, `SMTP_HOST`, `SMTP_PORT`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_CHAT_IDS`, `REDIS_URL`, `REDIS_PORT`, `QUEUE_MAX_ATTEMPTS`, `QUEUE_LEASE_S`, `LLM_BREAKER_FAILURES`, `LLM_BREAKER_RESET_S`.

## Groq progress at the end

- **Model (c): 345/500** (196 at the start of the night). Each 45-minute retry got another 14–17 rows, because Groq's daily token limit is a rolling 24-hour window. The 10:39 run got 53 rows as yesterday's usage aged out. The script stops at 11:00, so no more runs today.
- **Scorecard cache fill: not started.** That's step 2, which only runs once model (c) is complete. 0 of about 288 second opinions are cached, so there's no `baseline.json` yet.
- There are no log entries between 09:07 and 10:39. The machine probably slept, so one or two retries were missed.
- Final log line (11:00 IST): `model_c_done=0 (345/500 cached answers) fill_done=0 (0 cached second opinions)`. The script exited on its own.
- The answers are saved locally after every run, so nothing is lost. Rerunning `uv run python -m ml_service.llm_eval` (in `services/ml-service`) resumes at row 346.

## Failures and caveats

- Nothing failed. Both CI runs passed on the first attempt: stage-5 [run 46317438171](https://github.com/Sasanksurya/resolveiq/actions/runs/46317438171) (9 jobs) and stage-6 [run 46318093242](https://github.com/Sasanksurya/resolveiq/actions/runs/46318093242) (10 jobs, including notification-service).
- The Groq work just didn't finish. At the current rate (about 150k usable tokens a day), model (c) needs **about one more day**, and the scorecard fill (about 191k tokens) needs **about 1–2 more days**.
- Not tested end to end: `scripts/ci_stack.sh` and the CI scorecard job (they need the cache), and the Stage 6 queue inside the real gateway (not wired yet; that's Session 3).
- Not done: branch protection on `main` (your call), and the `GROQ_API_KEY` GitHub secret (so the LLM PR job skips for now).

## De-dup result (after the night, from your labels)

- You labelled all 200 pairs: 99 dup, 87 not dup, 14 unsure (left out). Your labels agree with the builder's intent on 150/150 synthetic pairs.
- `dedup_tune` chose a **threshold of 0.81**, the lowest with precision ≥ 0.90: **precision 0.900** (bootstrap 95% CI 0.75–1.00) and **recall 0.182** (TP 18, FP 2, FN 81, TN 85). Both false positives are real CFPB pairs.
- What this means: plain embedding similarity is a careful flag that misses most re-filings. It caught 5 of 59 retold complaints and 0 of 16 told in another language. To catch 80% you'd need a threshold of 0.60, at precision 0.83.
- Applied: `DEDUP_SIM_THRESHOLD=0.81` in `dedup.py` and `.env.example` ("provisional" removed). The Stage 3 de-dup box is ticked in PROJECT_PLAN, with the README and stage-5 progress updated. Tests: pipeline-worker 249 passed + 2 skipped, eval 45 passed. Report: [eval/dedup/tune_report.md](../eval/dedup/tune_report.md).
- Not built (idea): match on the amount and date pulled from the complaint text, plus cosine. That would likely catch far more re-filings at the same precision.

## Credentials you need to add (in `.env`, never committed)

| For | Variables | How |
|---|---|---|
| CI LLM job | GitHub secret `GROQ_API_KEY` | `gh secret set GROQ_API_KEY` (paste the key when asked) |
| Email | `SMTP_USER`, `SMTP_APP_PASSWORD` (+ `ALLOWED_EMAILS`) | Google Account → Security → App passwords (needs 2-step verification) |
| Telegram | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_CHAT_IDS` | @BotFather → /newbot; send your bot a message, then open `https://api.telegram.org/bot<token>/getUpdates` to read your chat id |
| Queue | `REDIS_URL=redis://127.0.0.1:6379/0` | then `docker compose up -d redis` (on the stage-6 branch) |

## Your next steps

1. **Resume Groq** (one command; it continues where it stopped and stops itself at the given time):
   `cd ~/projects/resolveiq && setsid nohup scripts/overnight_groq.sh >/dev/null 2>&1 &` (edit `STOP_AT_IST` in the script first if you want it to run past 11:00).
2. When model (c) hits 500/500, ask me to finish Session 1 (README classifier table, PROJECT_PLAN tick). When the scorecard fill is valid, ask me to commit the cache and write `eval/baseline.json`.
3. **Your manual job:** fill in `eval/golden/HANDCHECK.md`. (The de-dup labelling is done; see above.)
4. `gh secret set GROQ_API_KEY` to turn on the PR LLM job.
5. Add the email and Telegram credentials in the table above, then test with `uv run python -m riq_notify.send ...` (in `services/notification-service`, `NOTIFY_MODE=test`).
6. Then Stage 5 Session 5 (Langfuse traces) and Stage 6 Session 3 (wire the queue into the gateway), in either order.
