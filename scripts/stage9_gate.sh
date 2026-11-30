#!/usr/bin/env bash
# Stage 9 gate (see scripts/stage9_gate.py). Needs the compose stack up (db, redis, mock-bank, ml-service);
# it keeps running. No Groq calls; the only email is one alert to an ALLOWED_EMAILS address (NOTIFY_MODE=test).
# Writes docs/stages/stage-9-gate.md.
set -euo pipefail
cd "$(dirname "$0")/../services/gateway-api"
exec uv run --quiet python -u ../../scripts/stage9_gate.py "$@"
