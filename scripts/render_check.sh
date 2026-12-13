#!/usr/bin/env bash
# Prove the production image fits Render's free instance: run it with 512 MB and 0.1 CPU
# against a throwaway Postgres whose user is not a superuser, file one complaint end to
# end and report the peak memory. No live Groq calls (scripts/groq_stub.py answers).
#
#   scripts/render_check.sh          # builds the image first; BUILD=0 to reuse it
#   CPUS=1 scripts/render_check.sh   # faster, same memory limit
#   OWNER_ATTRS=NOCREATEROLE ...     # a database user that may not create roles
#   BURST=5 ...                      # then file 5 complaints at once
# Everything it creates is named riq-check-* and removed afterwards (KEEP=1 to keep it).
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
IMAGE=resolveiq-render:local NET=riq-check-net DB=riq-check-db STUB=riq-check-groq APP=riq-check-api
PORT=${PORT:-18080} CPUS=${CPUS:-0.1} OWNER_ATTRS=${OWNER_ATTRS:-CREATEROLE}

cleanup() {
  local status=$?
  rm -f "${samples:-}"
  [ "$status" = 0 ] || docker logs --tail 60 "$APP" 2>&1 || true
  [ "${KEEP:-0}" = 1 ] && return
  docker rm -f "$APP" "$STUB" "$DB" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT
[ "${BUILD:-1}" = 1 ] && docker build -q -f Dockerfile.render -t "$IMAGE" . >/dev/null

docker rm -f "$APP" "$STUB" "$DB" >/dev/null 2>&1 || true
docker network create "$NET" >/dev/null 2>&1 || true
pg_password=$(openssl rand -hex 16)
docker run -d --name "$DB" --network "$NET" -e POSTGRES_PASSWORD="$(openssl rand -hex 16)" pgvector/pgvector:pg17 >/dev/null
until docker exec "$DB" pg_isready -h 127.0.0.1 -q; do sleep 1; done
# Like a hosted database: an owner that is no superuser; the extension already exists.
docker exec -i "$DB" psql -q -v ON_ERROR_STOP=1 -U postgres <<SQL
CREATE ROLE resolveiq LOGIN $OWNER_ATTRS PASSWORD '$pg_password';
CREATE DATABASE resolveiq OWNER resolveiq;
\c resolveiq
CREATE EXTENSION vector;
SQL

docker run -d --name "$STUB" --network "$NET" -v "$ROOT/scripts/groq_stub.py:/stub.py:ro" "$IMAGE" python /stub.py >/dev/null

password=$(openssl rand -hex 12)
hash=$(docker run --rm -e P="$password" "$IMAGE" python -c 'import os; from app.auth import hash_password; print(hash_password(os.environ["P"]))')
bank_key=$(openssl rand -hex 24)
started=$(date +%s)
docker run -d --name "$APP" --network "$NET" --memory=512m --memory-swap=512m --cpus="$CPUS" \
  -p "127.0.0.1:$PORT:10000" -e PORT=10000 \
  -e DATABASE_URL="postgresql://resolveiq:$pg_password@$DB:5432/resolveiq" \
  -e GROQ_API_KEY=stub-key -e GROQ_BASE_URL="http://$STUB:8765" \
  -e BANK_API_KEY="$bank_key" -e JWT_SECRET="$(openssl rand -hex 32)" \
  -e DEMO_ANALYST_USERNAME=demo -e DEMO_ANALYST_PASSWORD_HASH="$hash" \
  -e MANAGER_USERNAME=checker -e MANAGER_PASSWORD_HASH="$hash" "$IMAGE" >/dev/null

# Every `docker exec` costs the container about 60 ms of CPU, a large share of 0.1 CPU. So
# one long-running shell samples process memory ("anon"), instead of an exec per sample.
samples=$(mktemp)
sample_memory() {
  docker exec "$APP" sh -c 'while :; do
    while read -r key value; do [ "$key" = anon ] && echo "$value"; done </sys/fs/cgroup/memory.stat
    sleep 2; done' >"$samples" 2>/dev/null &
}

# Times the two things that matter on Render: when the health path first answers 200 (the
# deploy's health check) and when it says "ok" (the console starts sending requests). A check
# that takes over 5 s after that first 200 counts as missed, as Render would count it.
wait_up() {  # seconds are since $started
  local out listening='' missed=0 slowest=0
  sample_memory
  while :; do
    if out=$(curl -fs -m 5 -w '\n%{time_total}' "http://127.0.0.1:$PORT/v1/healthz" 2>/dev/null); then
      [ -n "$listening" ] || listening=$(($(date +%s) - started))
      slowest=$(awk -v a="$slowest" -v b="${out##*$'\n'}" 'BEGIN {print (b > a) ? b : a}')
      case "$out" in *'"ok"'*) break ;; esac
    elif [ -n "$listening" ]; then
      missed=$((missed + 1))
    fi
    [ "$(docker inspect -f '{{.State.Running}}' "$APP")" = true ] || exit 1
    sleep 2
  done
  echo "$1: health first 200 after $listening s, ready after $(($(date +%s) - started)) s at $CPUS CPU;" \
    "slowest health check $slowest s, missed $missed"
  echo "$1: process memory seen up to $(awk '$1 > m {m = $1} END {print int(m / 1048576)}' "$samples") MB," \
    "cgroup peak $(($(docker exec "$APP" cat /sys/fs/cgroup/memory.peak) / 1048576)) MB," \
    "OOM kills $(docker exec "$APP" awk '$1 == "oom_kill" {print $2}' /sys/fs/cgroup/memory.events)"
}
wait_up "first boot (seeds the empty database)"

# A cold start as on Render after 15 idle minutes: new process, database already seeded.
docker restart "$APP" >/dev/null
started=$(date +%s)
wait_up "cold start (database ready)"

(cd services/pipeline-worker && uv run -q python ../../scripts/render_check.py \
  "http://127.0.0.1:$PORT" "$APP" "$bank_key" "$password")
