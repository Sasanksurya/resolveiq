#!/usr/bin/env bash
# Start the stack with the "demo" profile and open a Cloudflare quick tunnel to the frontend.
#
#   scripts/demo_up.sh        # prints the public https://....trycloudflare.com URL
#   scripts/demo_down.sh      # stops the tunnel and the demo frontend
#
# cloudflared runs from its Docker image (nothing to install, no account). Only the nginx
# frontend is exposed; it adds the bank API key on the server. This script never reads or
# prints .env: docker compose does that itself.
set -euo pipefail
cd "$(dirname "$0")/.."

compose() { docker compose -f docker-compose.yml -f docker-compose.demo.yml --profile demo "$@"; }

command -v docker >/dev/null || { echo "docker is not installed or not on PATH" >&2; exit 1; }
[ -f .env ] || { echo ".env is missing: copy .env.example to .env and fill it in first" >&2; exit 1; }

# A database made before a later release lacks new columns, and the console then answers 500
# ("column ... does not exist"). app.migrate is idempotent (ADD COLUMN IF NOT EXISTS), so run it every time.
command -v uv >/dev/null || { echo "uv is required (it runs app.migrate); see CLAUDE.md" >&2; exit 1; }
echo "Starting the database and bringing its schema up to date..."
compose up -d --wait db
(cd services/gateway-api && uv run python -m app.migrate)

echo "Starting the stack (demo profile)..."
compose up -d --build

# The frontend must answer locally before the URL is worth sharing.
local_addr="$(compose port frontend 8080)"
for _ in $(seq 1 30); do
  curl -fsS "http://${local_addr}/healthz" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "http://${local_addr}/healthz" >/dev/null || { echo "frontend did not come up on ${local_addr}" >&2; exit 1; }

# cloudflared prints the quick-tunnel URL in its log; api.trycloudflare.com is its control plane, not the tunnel.
url=""
for _ in $(seq 1 60); do
  url="$(compose logs --no-color --no-log-prefix tunnel 2>/dev/null \
         | grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' | grep -v '^https://api\.' | head -n 1 || true)"
  [ -n "$url" ] && break
  sleep 1
done
if [ -z "$url" ]; then
  echo "No tunnel URL after 60 s. Last tunnel log lines:" >&2
  compose logs --no-color --tail 20 tunnel >&2 || true
  echo "Run scripts/demo_down.sh to stop it." >&2
  exit 1
fi

cat <<MSG

Demo is live:   ${url}
Local check:    http://${local_addr}
Stop it:        scripts/demo_down.sh

The URL changes every time the tunnel starts. Notifications are console-only, customer
contacts are made up, and new cases + assistant questions are capped per day (DEMO_DAILY_CASE_CAP).
MSG
