#!/usr/bin/env bash
# Stage 8 gate (see scripts/stage8_gate.py). Needs the compose stack up (db, mock-bank, ml-service);
# it keeps running. No Groq calls, nothing sent. Writes docs/stages/stage-8-gate.md.
set -euo pipefail
cd "$(dirname "$0")/../services/gateway-api"
exec uv run --quiet python -u ../../scripts/stage8_gate.py "$@"
