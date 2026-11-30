#!/usr/bin/env bash
# Back up the compose database from the host: runs scripts/backup/pg_backup.sh in a throwaway
# container of the database's own image (pgvector/pgvector:pg17, so pg_dump matches the server).
#
#   scripts/backup_db.sh                  # dump into $BACKUP_DIR (default ./backups), prune > 7 days
#   BACKUP_RETENTION_DAYS=14 scripts/backup_db.sh
#
# Nightly from the host instead of compose:  crontab -e  ->
#   30 20 * * * cd /path/to/resolveiq && scripts/backup_db.sh >> backups/backup.log 2>&1   # 02:00 IST
# The password goes to the container as an env var, never on the command line.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

dir="${BACKUP_DIR:-./backups}"
mkdir -p "$dir"
dir="$(cd "$dir" && pwd)"
export PGPASSWORD="$POSTGRES_PASSWORD"
exec docker run --rm --network "${BACKUP_NETWORK:-resolveiq_default}" \
  --user "$(id -u):$(id -g)" --entrypoint sh \
  -e PGHOST="${BACKUP_PGHOST:-db}" -e PGUSER="$POSTGRES_USER" -e PGPASSWORD -e PGDATABASE="$POSTGRES_DB" \
  -e BACKUP_DIR=/backups -e BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}" \
  -e BACKUP_PREFIX="${BACKUP_PREFIX:-resolveiq}" \
  -v "$dir":/backups -v "$PWD/scripts/backup":/scripts:ro \
  "${BACKUP_IMAGE:-pgvector/pgvector:pg17}" /scripts/pg_backup.sh
