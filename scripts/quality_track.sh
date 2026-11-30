#!/usr/bin/env bash
# Score the golden set and log it to MLflow (experiment riq-quality); exit 3 on a regression.
#   scripts/quality_track.sh              # replay the LLM cache (0 Groq calls; INVALID if the cache has gaps)
#   scripts/quality_track.sh --mock-llm   # offline mock LLM: checks the plumbing, not model quality
# Needs the compose stack (db, mock-bank, ml-service). Judge / RAGAS reports, once their runners
# exist, are logged the same way: (cd services/ml-service && uv run python -m ml_service.quality log <file> --source judge)
set -euo pipefail
cd "$(dirname "$0")/.."
(cd eval && uv run --quiet python -m riq_eval.scorecard "$@" >/dev/null) || echo "scorecard exit $? (an invalid run is logged but never alerts)"
cd services/ml-service
exec uv run --quiet python -m ml_service.quality log ../../eval/reports/scorecard.json --source scorecard
