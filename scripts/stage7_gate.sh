#!/usr/bin/env bash
# Stage 7 gate on kind (see scripts/stage7_gate.py). Stops compose while the cluster runs,
# starts it again at the end, then stops the kind node. Writes docs/stages/stage-7-gate.md.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 -u scripts/stage7_gate.py "$@"
