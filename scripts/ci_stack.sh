#!/usr/bin/env bash
# Bring up what the scorecard needs on a CI runner, without Docker images:
# Postgres comes from the workflow's service container; this script seeds the mock
# bank, fetches the classifier (SHA-256 checked), starts mock-bank and ml-service with
# uvicorn in the background, waits for /health and indexes the RBI clauses.
#
#   scripts/ci_stack.sh       # env: DATABASE_URL, MOCK_BANK_DB_USER/PASSWORD,
#                             #      TEST_CUSTOMER_EMAIL/PHONE (dummy values in CI)
# Logs: /tmp/riq-mock-bank.log, /tmp/riq-ml-service.log
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)

wait_health() {  # url, name, seconds
  for _ in $(seq 1 "$3"); do
    curl -fs "$1" >/dev/null 2>&1 && { echo "$2 is up"; return 0; }
    sleep 2
  done
  echo "$2 did not become healthy; last log lines:" >&2
  tail -40 "/tmp/riq-$2.log" >&2 || true
  return 1
}

model_path=$(scripts/fetch_model.sh | sed -n 's/^CLASSIFIER_MODEL_PATH=//p')

(cd services/mock-bank && uv sync -q && uv run python seed.py)
(cd services/mock-bank && nohup uv run uvicorn app.main:app --host 127.0.0.1 --port 8001 \
  > /tmp/riq-mock-bank.log 2>&1 &)
(cd services/ml-service && uv sync -q && CLASSIFIER_MODEL_URI="$model_path" ML_PRELOAD=1 \
  nohup uv run uvicorn ml_service.api:app --host 127.0.0.1 --port 8002 > /tmp/riq-ml-service.log 2>&1 &)

wait_health http://127.0.0.1:8001/health mock-bank 60
wait_health http://127.0.0.1:8002/health ml-service 300   # first start downloads MiniLM + cross-encoder

# The RBI index table (and the pgvector extension) normally comes from app.migrate; create just it here.
(cd services/pipeline-worker && uv sync -q && uv run python -c \
  'import os, psycopg; c = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True); c.execute(open("sql/rbi_chunks.sql").read())')
(cd services/pipeline-worker && ML_SERVICE_URL=http://127.0.0.1:8002 uv run python -m riq_pipeline.index_rbi)
echo "stack ready (repo $ROOT)"
