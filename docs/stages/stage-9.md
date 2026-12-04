# Stage 9 — Monitoring, backups and runbooks

Goal: every service exposes Prometheus metrics and writes JSON logs that carry the complaint's case id; a Grafana dashboard and alert rules watch them and email the operator; the database is backed up nightly with a restore that has actually been tested; runbooks say what to do when things break.

Sources: `docs/PROJECT_PLAN.md` (Stage 9), `docs/stages/stage-8.md`.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Metrics library | A small hand-written exporter (`riq_pipeline/metrics.py`: counters, gauges, histograms, scrape-time callbacks, Prometheus text format). ml-service keeps an identical copy (it doesn't depend on riq_pipeline); a test keeps the two in sync. | No new dependency; the format is simple and the code is short enough to read. |
| Where metrics live | Gateway and ml-service: `GET /metrics` on their API. Worker and notification-service have no API, so they start a tiny HTTP server (`METRICS_PORT`, 9101 / 9102). | Prometheus scrapes everything the same way. |
| Expensive metrics | Queue depth, dead-letter size and RBI-deadline breaches are read at scrape time (Redis, one SQL query) and cached for 15 s. | Always current; no background job. |
| RBI deadline | A case is breaching when it is still open (not approved / edited_and_approved) `RBI_RESOLUTION_DAYS` (30) after it was received; "at risk" from day 25. | RB-IOS 2021: the customer may go to the Ombudsman if the bank has not replied within 30 days. |
| Correlation id | The case id (`RIQ-…`). A context variable carries it; the JSON log formatter adds it to every line; the gateway returns it as `X-Correlation-ID`. | One id to grep across gateway, worker and notifier logs. |
| Logs | JSON lines on stdout (`riq_pipeline/logjson.py`). Existing `json.dumps(...)` messages are merged into the line, not double-encoded. No Loki/ELK. | 5 GB laptop; `docker logs ... \| jq` is enough. |
| Monitoring stack | Prometheus, Alertmanager and Grafana in `docker-compose.yml` under the `monitoring` profile (off by default). Config in `deploy/monitoring/`. | ~250 MB extra, only when wanted. |
| Alert delivery | Alertmanager posts to the notification-service's `/alerts` webhook (bearer token), which emails `ALERT_EMAIL` through riq_notify. | Reuses the test-mode allowlist: in `NOTIFY_MODE=test` only `ALLOWED_EMAILS` can receive an alert. Alertmanager's own SMTP would bypass it. |
| Backups | `scripts/backup/pg_backup.sh` (pg_dump custom format, checksum, verify with pg_restore --list, prune older than `BACKUP_RETENTION_DAYS`=7). Runs from the host (`scripts/backup_db.sh`, a throwaway pgvector container), from compose (`db-backup`, `backup` profile, nightly) and from a Helm CronJob. | One script, three schedulers. Same pg17 image as the database: no version skew, nothing new to pull. |
| Restore drill | `scripts/restore_drill.sh`: latest dump → throwaway DB → compare RIQ-10002 and row counts with the live DB → drop it. | A backup is only real once it has been restored. |
| Gate stack | Like Stage 8: a throwaway DB `resolveiq_gate9`, this branch's gateway / worker / notifier / ml-service run locally with uv, Redis DB 9 on the compose Redis, Prometheus + Alertmanager + Grafana as a separate compose project scraping the host. Compose keeps running. No Groq (mock LLM). | The Groq script needs the compose stack; the compose containers run older code. |

## Sessions

### Session 1 — Metrics and JSON logs
`metrics.py`, `logjson.py`; instrument gateway (requests, latency, errors, RBI breaches), worker (jobs, queue depth, dead letters), LLM chain (latency, tokens, fallbacks), circuit breakers (state), notifier (outbox sends, alert emails), ml-service (requests, latency, predictions).
**Done when:** tests show each service's `/metrics` output and a log line with the case id.

### Session 2 — Prometheus, Grafana, alerts
`deploy/monitoring/` (prometheus.yml, alert rules, alertmanager.yml, Grafana provisioning + `resolveiq.json` dashboard); compose `monitoring` profile; notifier `/alerts` webhook. Rules: dead-letter > 0, queue backlog, 5xx error rate, LLM fallback spike, RBI deadline breaches.
**Done when:** `promtool check rules` passes and a webhook test turns an alert into one allowlisted email.

### Session 3 — Backups and restore drill
`pg_backup.sh`, `backup_db.sh`, `restore_drill.sh`, compose `db-backup`, Helm `backup-cronjob.yaml` (+ PVC, values).
**Done when:** a backup is created, the drill matches RIQ-10002, old files are pruned, `helm lint` passes.

### Session 4 — Runbooks and SLOs
`docs/runbooks/` (dead-letter, Groq outage, DB restore), `docs/ops/slos.md`.

### Session 5 — Gate check
`scripts/stage9_gate.sh` prints PASS/FAIL:
1. every service exposes `/metrics`
2. the Grafana dashboard shows live data
3. a simulated dead-letter fires an alert email
4. a backup is created
5. the restore drill matches RIQ-10002
6. retention prunes old files
7. `helm lint` passes with the CronJob
8. RIQ-10002 unchanged

## Gate result (30 Nov 2026): **PASS**, 9/9

Run with `scripts/stage9_gate.sh` (evidence: [stage-9-gate.md](stage-9-gate.md)). Compose kept running; no Groq calls; one alert email to the allowlisted address; nothing else sent.

| # | Check | Result |
|---|---|---|
| 1 | Every service exposes `/metrics` (gateway, worker, notifier, ml-service; 4/4 Prometheus targets up; JSON logs carry the case id) | PASS |
| 2 | Grafana dashboard shows live data (13/15 panels; the 2 empty ones count events that didn't happen: 5xx, LLM fallbacks) | PASS |
| 3 | A simulated dead-letter fires an alert email (46 s from dead job to email) | PASS |
| 4 | A backup is created (29 MB, checksum verified) | PASS |
| 5 | The restore drill matches RIQ-10002 (restore 12 s, 15/15 tables) | PASS |
| 6 | Retention prunes files older than 7 days (8 and 10 days pruned, 6 kept) | PASS |
| 7 | `helm lint` passes with the backup CronJob | PASS |
| 8 | Alert rules pass promtool unit tests (extra) | PASS |
| 9 | RIQ-10002 unchanged | PASS |

What the gate does not cover: Prometheus/Grafana inside Kubernetes (the chart has scrape annotations, but no monitoring stack is deployed there; kind stayed off), and the plan's incident drill + postmortem (turn off Groq, kill a pod), which is still open for the full Stage 9 gate.

## Incident drill (1 Dec 2026)

`scripts/incident_drill.sh` on the live compose stack (compose stays up): **PASS 11/11**. Groq off (worker pointed at a closed port) → case to a human in 15 s with "all models failed", no draft; Groq back → checked draft (from the fallback gpt-oss-20b, because qwen was at its daily limit); worker `SIGKILL`ed mid-case → resumed from its checkpoint and settled exactly once ~307 s later (the 300 s queue lease). Postmortem and actions: [postmortem-2026-12-01-incident-drill.md](../ops/postmortem-2026-12-01-incident-drill.md). Not covered: killing a pod in kind, and watching the alert emails (monitoring profile was off).
