#!/usr/bin/env bash
# Stop the Cloudflare tunnel and the demo frontend, then put gateway-api and pipeline-worker back on
# the normal settings (recreated from docker-compose.yml alone: no DEMO_MODE, no cap, your .env
# notification settings). The database, Redis, mock bank and ML service are not touched.
set -euo pipefail
cd "$(dirname "$0")/.."

compose() { docker compose -f docker-compose.yml -f docker-compose.demo.yml --profile demo "$@"; }

compose stop tunnel frontend
compose rm -f tunnel frontend

# Base file only: compose sees the changed config and recreates just these two services.
docker compose -f docker-compose.yml up -d --no-deps --wait --wait-timeout 120 gateway-api pipeline-worker

cat <<'MSG'

Tunnel and demo frontend stopped; the public URL no longer works.
gateway-api and pipeline-worker are back on your normal settings (DEMO_MODE and the daily cap are off).
MSG
