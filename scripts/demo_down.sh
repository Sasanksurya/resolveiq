#!/usr/bin/env bash
# Stop the Cloudflare tunnel and the demo frontend. Nothing else is touched: the database, Redis,
# mock bank, ML service, gateway and worker keep running.
set -euo pipefail
cd "$(dirname "$0")/.."

compose() { docker compose -f docker-compose.yml -f docker-compose.demo.yml --profile demo "$@"; }

compose stop tunnel frontend
compose rm -f tunnel frontend

cat <<'MSG'

Tunnel and demo frontend stopped; the public URL no longer works.
gateway-api and pipeline-worker still run with the demo-safe settings (console notifications, daily cap).
To put them back on your normal .env settings:  docker compose up -d
MSG
