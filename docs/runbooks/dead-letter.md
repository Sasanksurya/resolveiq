# Runbook: dead-letter list not empty

**Alert:** `DeadLetterNotEmpty` (critical), sometimes `QueueBacklog` (warning) first.
**Means:** a pipeline job failed `QUEUE_MAX_ATTEMPTS` (5) times, or an outbox message (customer email, status message, bank webhook) failed `OUTBOX_MAX_ATTEMPTS` (5) times. Nothing is lost: the case is marked `needs_human` and the item waits on a list.
**Customer impact:** that customer's reply is late. RBI clock keeps running (30 days).

## 1. See what is dead (2 min)

Grafana → ResolveIQ → *Dead-letter size* shows which queue (`pipeline` or `outbox`).

```bash
# pipeline jobs (compose; in Kubernetes: kubectl -n resolveiq exec deploy/pipeline-worker -- python -m app.worker dead)
docker exec resolveiq-pipeline-worker python -m app.worker dead
```

```bash
# outbox rows
docker exec -i resolveiq-db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "SELECT id, case_id, kind, attempts, last_error FROM riq.outbox WHERE status = 'dead' ORDER BY id"
```

The alert email names the case id and the error type. Follow the case across services with its correlation id:

```bash
docker logs resolveiq-pipeline-worker 2>&1 | jq -c 'select(.correlation_id == "RIQ-10042")'
```

## 2. Find the cause

| `last_error` looks like | Usually | Do |
|---|---|---|
| `ManualReplyNeeded`, `LLMFailed`, `circuit open` | Groq down or rate-limited | [groq-outage.md](groq-outage.md) |
| `BankUnavailable`, `bank skipped: circuit open` | mock bank / core banking down | check `docker ps`, mock-bank logs; wait for the breaker (30 s) |
| `ConnectError` to ml-service | ml-service down or still loading models | `docker logs resolveiq-ml-service`; it takes ~2 min to load |
| `worker lease expired` | worker killed / OOM five times | `docker inspect` exit code 137 = OOM; check memory |
| `OperationalError`, `connection refused` (DB) | Postgres down | [db-restore.md](db-restore.md) if data is damaged |
| SMTP `535` / `auth` (outbox) | Gmail app password revoked | new app password in `.env`, restart worker |
| anything else | a bug | open an issue with the case id and the log lines |

## 3. Fix, then retry

Retry only after the cause is fixed, or it dies again.

```bash
docker exec resolveiq-pipeline-worker python -m app.worker requeue <job_id>
```

```sql
-- outbox row: back to pending, sent on the next pass (2 s)
UPDATE riq.outbox SET status = 'pending', attempts = 0, next_attempt_at = now(), last_error = NULL WHERE id = <id>;
```

A requeued case resumes from its LangGraph checkpoint; finished steps are not repeated, and no email is sent twice (outbox rows are locked and marked once sent).

If the case can't be automated, an analyst handles it in the console (it is already `needs_human`) and the dead job can stay on the list as a record.

## 4. Close

The alert resolves on its own when the list is empty (Alertmanager sends a RESOLVED email). If a customer waited more than a day, note it in the incident log.
