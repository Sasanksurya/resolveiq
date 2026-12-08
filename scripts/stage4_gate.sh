#!/usr/bin/env bash
# Stage 4 gate check on a fresh, throwaway docker compose project.
#
#   docker compose down          # stop the normal stack first (no -v: keeps its data)
#   scripts/stage4_gate.sh       # build the gate stack, seed, run every check
#   scripts/stage4_gate.sh down  # delete the gate stack and its volume afterwards
#
# The gate stack is the compose project "resolveiq-gate". Its database volume is
# separate from the normal "resolveiq" project's, so nothing here can delete the
# normal stack's cases. After the checks, the gateway is left running with your
# own .env login and the normal Groq models, ready for the console recording.
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT=resolveiq-gate
MISSING_MODEL="riq-gate/model-that-does-not-exist"
compose() { docker compose -p "$PROJECT" -f docker-compose.yml -f docker-compose.gate.yml "$@"; }

if [[ "${1:-}" == "down" ]]; then
  compose down -v
  exit 0
fi

if [[ -n "$(docker compose -p resolveiq ps -q)" ]]; then
  echo "The normal stack is running. Stop it first with: docker compose down   (no -v)" >&2
  exit 1
fi

# The mock bank's answer key is computed as of 2026-11-28, so Verify must count to the same day.
export VERIFY_AS_OF_DATE=2026-11-28

# One-off analyst and checker logins for this run only. Shell variables win over .env in
# compose, so the gate gateway accepts them; your own logins in .env are unchanged.
GATE_ANALYST_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
export GATE_ANALYST_PASSWORD
ANALYST_PASSWORD_HASH="$(cd services/gateway-api && uv run --quiet python -c \
  'import os; from app.auth import hash_password; print(hash_password(os.environ["GATE_ANALYST_PASSWORD"]))')"
export ANALYST_PASSWORD_HASH
GATE_MANAGER_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
export GATE_MANAGER_PASSWORD
MANAGER_PASSWORD_HASH="$(cd services/gateway-api && uv run --quiet python -c \
  'import os; from app.auth import hash_password; print(hash_password(os.environ["GATE_MANAGER_PASSWORD"]))')"
export MANAGER_PASSWORD_HASH MANAGER_USERNAME=gate-checker

wait_healthy() {
  local name=$1
  for _ in $(seq 1 90); do
    [[ "$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null)" == "healthy" ]] && return 0
    sleep 2
  done
  echo "$name did not become healthy" >&2
  return 1
}

restart_gateway() {  # GROQ_MODEL / GROQ_FALLBACK_MODEL come from the caller's environment
  # The pipeline-worker is what calls Groq (cases are queued), so it must be recreated too.
  compose up -d --no-deps --force-recreate gateway-api pipeline-worker >/dev/null
  wait_healthy resolveiq-gateway-api
}

echo "== fresh gate stack ($PROJECT)"
compose down -v
compose up -d db
wait_healthy resolveiq-db

echo "== seed the mock bank and migrate the riq schema"
(cd services/mock-bank && uv run --quiet python seed.py)
ADMIN_URL="$(cd services/mock-bank && uv run --quiet python -c \
  'from app.config import get_admin_database_url as g; print(g())')"
(cd services/gateway-api && DATABASE_URL="$ADMIN_URL" uv run --quiet python -m app.migrate)

echo "== start mock-bank, ml-service and gateway-api"
compose up -d --build
wait_healthy resolveiq-gateway-api

echo "== index the RBI clauses"
# A fresh ml-service is slow on its first /embed call, so allow longer than the 10 s default.
(cd services/pipeline-worker && ML_SERVICE_URL=http://127.0.0.1:8002 ML_SERVICE_TIMEOUT_S=120 \
  uv run --quiet python -m riq_pipeline.index_rbi)

gate() { (cd services/gateway-api && uv run --quiet python ../../scripts/stage4_gate.py "$@"); }
status=0

echo "== checks 1-8 (normal models)"
gate main || status=1

echo "== check 9a (GROQ_MODEL forced to fail)"
GROQ_MODEL="$MISSING_MODEL" restart_gateway
gate primary-down || status=1

echo "== check 9b (both Groq models forced to fail)"
GROQ_MODEL="$MISSING_MODEL" GROQ_FALLBACK_MODEL="$MISSING_MODEL" restart_gateway
gate all-down || status=1

echo "== restore normal models and your own .env logins (for the console recording)"
unset ANALYST_PASSWORD_HASH MANAGER_USERNAME MANAGER_PASSWORD_HASH
restart_gateway

if [[ $status -eq 0 ]]; then echo "STAGE 4 GATE: PASS"; else echo "STAGE 4 GATE: FAIL"; fi
exit $status
