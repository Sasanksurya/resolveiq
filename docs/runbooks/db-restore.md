# Runbook: restore the database from a backup

**When:** the database is lost or damaged (volume deleted, bad migration, rows deleted by mistake). Not for a Postgres that is merely down: restart it first (`docker compose up -d db`), the data volume survives restarts.
**Backups:** nightly `pg_dump` (custom format) + `.sha256`, kept 7 days. Compose: `./backups/` (`db-backup` service or `scripts/backup_db.sh`). Kubernetes: PVC `postgres-backups` (CronJob `postgres-backup`, 02:00 IST).
**Targets:** RPO 24 h (at most one day of cases lost; cases are also in the bank's own system and can be re-sent with the same Idempotency-Key). RTO 30 min (the restore itself took 12 s for 29 MB in the drill).

## 0. Practise first

```bash
scripts/restore_drill.sh       # restores the latest dump into a throwaway DB and checks RIQ-10002
```

Run it monthly and after any schema change. If the drill fails, the backups are not good: fix that before anything else.

**No backup at all** (e.g. a new machine): migrate, seed the mock bank, then `cd services/gateway-api && uv run python -m app.seed_demo` recreates RIQ-10002. Other cases can't be recovered this way; its fingerprint is new, so earlier gate reports keep the old one.

## 1. Stop writers (so nothing writes into a half-restored DB)

```bash
docker compose stop gateway-api pipeline-worker
```

Kubernetes: `kubectl -n resolveiq scale deploy/gateway-api deploy/pipeline-worker deploy/notification-service --replicas=0`.
Complaints sent by the bank meanwhile get errors; the bank re-sends them with the same Idempotency-Key (the API contract), so none are lost.

## 2. Pick and verify the dump

```bash
ls -lt backups/ | head
(cd backups && sha256sum -c resolveiq-<stamp>.dump.sha256)
```

Pick the newest dump from **before** the damage (for a bad migration, the one before it ran).

## 3. Keep the damaged database, restore into a fresh one

```bash
set -a; . ./.env; set +a
docker exec -i resolveiq-db psql -U "$POSTGRES_USER" -d postgres -c "ALTER DATABASE $POSTGRES_DB RENAME TO ${POSTGRES_DB}_damaged"
docker exec -i resolveiq-db psql -U "$POSTGRES_USER" -d postgres -c "CREATE DATABASE $POSTGRES_DB"
docker exec -i resolveiq-db pg_restore --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB" < backups/resolveiq-<stamp>.dump
```

(The rename fails while connections are open: step 1 stops them.) If the whole Postgres volume is gone, `docker compose up -d db` first; the roles (app, mock-bank read-only) are recreated by `uv run python -m app.migrate` and `services/mock-bank/seed.py` before `pg_restore`.

## 4. Check

```bash
docker exec -i resolveiq-db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "SELECT count(*), max(created_at) FROM riq.cases"
```

The newest case should be from shortly before the backup. Spot-check RIQ-10002 and its audit trail.

## 5. Start writers and catch up

```bash
docker compose up -d gateway-api pipeline-worker
```

Jobs still on the Redis queue for cases that no longer exist will fail and dead-letter: list them (`python -m app.worker dead`) and ask the bank to re-send those complaints (same Idempotency-Key). Watch Grafana for 15 minutes: error rate back to 0, queue draining.

## 6. Clean up

After a week without problems: `DROP DATABASE <db>_damaged`. Write the postmortem (what broke, data lost = time between backup and failure, restore time).
