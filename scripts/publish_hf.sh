#!/usr/bin/env bash
# Publish the classifier + golden set to Hugging Face (see scripts/publish_hf.py).
#   HF_TOKEN=hf_... scripts/publish_hf.sh <hf-username> [--dry-run]
set -euo pipefail
cd "$(dirname "$0")/../services/ml-service"
exec uv run --quiet python ../../scripts/publish_hf.py "$@"
