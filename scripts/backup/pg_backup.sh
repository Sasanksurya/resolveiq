#!/bin/sh
# pg_backup.sh: one PostgreSQL backup, verified, checksummed, with old backups pruned.
#
# The same script runs from the host (scripts/backup_db.sh), from compose (db-backup service,
# `backup` profile, nightly) and from Kubernetes (Helm CronJob; the chart keeps a copy in
# deploy/helm/resolveiq/files/, a test keeps the two identical).
#
# Env:  PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE   (standard libpq variables)
#       BACKUP_DIR             where dumps go                 (default /backups)
#       BACKUP_RETENTION_DAYS  delete dumps older than this   (default 7; the newest is always kept)
#       BACKUP_PREFIX          file name prefix               (default resolveiq)
#
# Output: <prefix>-<UTC timestamp>.dump (pg_dump custom format: compressed, restorable table by
# table) and <file>.sha256. One JSON line per event on stdout. Exit code != 0 on any failure,
# and nothing is pruned unless the new backup succeeded.
set -eu

: "${PGHOST:?PGHOST is not set}" "${PGUSER:?PGUSER is not set}" "${PGDATABASE:?PGDATABASE is not set}"
dir="${BACKUP_DIR:-/backups}"
keep_days="${BACKUP_RETENTION_DAYS:-7}"
prefix="${BACKUP_PREFIX:-resolveiq}"
case "$keep_days" in ''|*[!0-9]*) echo "BACKUP_RETENTION_DAYS must be a whole number" >&2; exit 2;; esac
[ "$keep_days" -ge 1 ] || { echo "BACKUP_RETENTION_DAYS must be at least 1" >&2; exit 2; }

mkdir -p "$dir"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
name="$prefix-$stamp.dump"
tmp="$dir/.$name.partial"
trap 'rm -f "$tmp"' EXIT
started="$(date +%s)"

# 1. dump to a temporary name, so a half-written file never looks like a backup
pg_dump --format=custom --compress=6 --no-password --file="$tmp"
# 2. prove the archive is readable (lists every object without restoring)
objects="$(pg_restore --list "$tmp" | grep -c -v '^;')"
mv "$tmp" "$dir/$name"
(cd "$dir" && sha256sum "$name" > "$name.sha256")
bytes="$(wc -c < "$dir/$name" | tr -d ' ')"
sha="$(cut -d' ' -f1 "$dir/$name.sha256")"
echo "{\"event\": \"backup_created\", \"file\": \"$name\", \"bytes\": $bytes, \"objects\": $objects, \"sha256\": \"$sha\", \"seconds\": $(( $(date +%s) - started ))}"

# 3. retention: delete dumps older than keep_days (by file time), never the one just made
find "$dir" -maxdepth 1 -type f -name "$prefix-*.dump" -mmin +"$((keep_days * 1440))" ! -name "$name" |
  while read -r old; do
    rm -f "$old" "$old.sha256"
    echo "{\"event\": \"backup_pruned\", \"file\": \"$(basename "$old")\", \"older_than_days\": $keep_days}"
  done
# leftovers from a dump that was killed mid-way
find "$dir" -maxdepth 1 -type f -name ".$prefix-*.partial" -mmin +1440 -exec rm -f {} +
