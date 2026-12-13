#!/usr/bin/env bash
# Prepare the hosted database from your own terminal: the same steps the server runs on
# startup (app.bootstrap). Safe to run twice. The URL is read from the environment and
# never printed.
#
#   export DATABASE_URL='<Render dashboard > resolveiq-db > External Database URL>'
#   scripts/seed_render.sh
#
# The demo cases need GROQ_API_KEY (from the environment or .env); without it they are
# skipped and the server creates them.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)

if [ -z "${DATABASE_URL:-}" ]; then
  echo "DATABASE_URL is not exported. Copy the External Database URL from Render and run:" >&2
  echo "  export DATABASE_URL='...'" >&2
  exit 1
fi
# Never seed a local database by accident (.env's DATABASE_URL is not read: only the export counts).
case "$DATABASE_URL" in
  *localhost*|*127.0.0.1*) [ "${ALLOW_LOCAL:-}" = 1 ] || { echo "DATABASE_URL points at this machine; set ALLOW_LOCAL=1 if you mean it" >&2; exit 1; } ;;
esac

models="$ROOT/data/onnx"
(cd services/pipeline-worker && uv run -q --extra onnx --with scikit-learn==1.9.1 --with joblib \
  python ../../scripts/fetch_onnx_models.py "$models")
cd services/gateway-api
ONNX_MODEL_DIR="$models" CLASSIFIER_MODEL_VERSION=2 uv run -q --extra render python -m app.bootstrap
