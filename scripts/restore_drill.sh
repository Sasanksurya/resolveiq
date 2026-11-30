#!/usr/bin/env bash
# Restore drill: prove the latest backup can actually be restored, without touching the live DB.
#
#   scripts/restore_drill.sh                 # latest dump in $BACKUP_DIR (default ./backups)
#   scripts/restore_drill.sh backups/x.dump  # a specific dump
#
# 1. check the dump's SHA-256 against its .sha256 file
# 2. restore it into a throwaway database (riq_restore_drill_<time>) on the compose Postgres
# 3. compare RIQ-10002 (case row + its audit trail) with the live database: must be identical
# 4. every table in the archive must exist in the restored DB; report row counts next to live
# 5. drop the throwaway database (also on failure)
# Prints PASS/FAIL per check, the restore time (RTO) and the backup's age (RPO); exit 0 only on PASS.
# Live counts can be higher than restored ones: cases filed after the backup are expected.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

dir="${BACKUP_DIR:-./backups}"
dump="${1:-$(ls -1t "$dir"/resolveiq-*.dump 2>/dev/null | head -1 || true)}"
[ -n "$dump" ] && [ -f "$dump" ] || { echo "FAIL  no backup found in $dir (run scripts/backup_db.sh)"; exit 1; }
db_container="${DB_CONTAINER:-resolveiq-db}"
drill="riq_restore_drill_$(date -u +%Y%m%d%H%M%S)"
case_id="${DRILL_CASE_ID:-RIQ-10002}"
fails=0
psql_on() { docker exec -i "$db_container" psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -Atq "${@:2}"; }
ok()   { echo "PASS  $*"; }
bad()  { echo "FAIL  $*"; fails=$((fails + 1)); }
cleanup() { psql_on postgres -c "DROP DATABASE IF EXISTS $drill WITH (FORCE)" >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo "Restore drill: $(basename "$dump") -> $drill (live DB untouched)"

# 1. checksum
if [ -f "$dump.sha256" ] && (cd "$(dirname "$dump")" && sha256sum --quiet -c "$(basename "$dump").sha256"); then
  ok "checksum matches $(basename "$dump").sha256"
else
  bad "checksum missing or wrong"; exit 1
fi
age_h=$(( ($(date +%s) - $(stat -c %Y "$dump")) / 3600 ))

# 2. restore (owners and grants kept: the roles exist on this server)
psql_on postgres -c "CREATE DATABASE $drill"
started=$(date +%s)
if docker exec -i "$db_container" pg_restore --exit-on-error -U "$POSTGRES_USER" -d "$drill" < "$dump"; then
  ok "pg_restore finished without errors in $(( $(date +%s) - started )) s (RTO for this size)"
else
  bad "pg_restore reported errors"; exit 1
fi

# 3. RIQ-10002 identical to live
fp="SELECT coalesce((SELECT md5(c::text) FROM riq.cases c WHERE case_id = '$case_id'), 'missing') || ':' ||
     (SELECT count(*) || ':' || coalesce(md5(string_agg(a::text, '|' ORDER BY id)), '-')
        FROM riq.audit_log a WHERE case_id = '$case_id')"
live_fp="$(psql_on "$POSTGRES_DB" -c "$fp")"
drill_fp="$(psql_on "$drill" -c "$fp")"
if [ "$live_fp" = "$drill_fp" ] && [ "${live_fp%%:*}" != "missing" ]; then
  ok "$case_id matches live (case row + $(echo "$live_fp" | cut -d: -f2) audit rows; fingerprint ${live_fp:0:12}...)"
else
  bad "$case_id differs: live ${live_fp:0:40} restored ${drill_fp:0:40}"
fi

# 4. every archived table is there; row counts next to live
expected="$(docker exec -i "$db_container" pg_restore --list < "$dump" | grep -c ' TABLE DATA ' || true)"
counts="SELECT n.nspname || '.' || c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p') AND n.nspname NOT IN ('pg_catalog', 'information_schema') ORDER BY 1"
restored_tables="$(psql_on "$drill" -c "$counts" | wc -l)"
if [ "$restored_tables" -ge "$expected" ]; then
  ok "$restored_tables tables restored (archive has data for $expected)"
else
  bad "only $restored_tables tables restored, archive has $expected"
fi
for t in riq.cases riq.audit_log riq.outbox bank.customers bank.transactions; do
  r="$(psql_on "$drill" -c "SELECT count(*) FROM $t" 2>/dev/null || echo '?')"
  l="$(psql_on "$POSTGRES_DB" -c "SELECT count(*) FROM $t" 2>/dev/null || echo '?')"
  printf '      %-20s restored %8s   live %8s\n' "$t" "$r" "$l"
done

echo "      backup age ${age_h} h (RPO: data written after the backup would be lost)"
if [ "$fails" -eq 0 ]; then echo "DRILL PASS"; else echo "DRILL FAIL ($fails)"; exit 1; fi
