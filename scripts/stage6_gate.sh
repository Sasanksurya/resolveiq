#!/usr/bin/env bash
# Stage 6 gate check (see scripts/stage6_gate.py for what is real and what is mocked).
# Needs the normal db and redis containers up: docker compose up -d db redis
# Uses a throwaway database and queue; no Groq calls; sends 2 allowlisted emails.
set -euo pipefail
cd "$(dirname "$0")/../services/gateway-api"
exec uv run --quiet python ../../scripts/stage6_gate.py "$@"
