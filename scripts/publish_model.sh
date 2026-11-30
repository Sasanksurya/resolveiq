#!/usr/bin/env bash
# Package the registered classifier and publish it as a GitHub Release asset, so CI
# (and anyone without the git-ignored MLflow store) can fetch it with fetch_model.sh.
#
#   scripts/publish_model.sh [model_dir_id] [tag]
#
# The tarball is reproducible (sorted names, fixed mtime/owner, gzip -n), so the same
# model always has the same SHA-256. Writes the hash to config/classifier_model.sha256.
set -euo pipefail
cd "$(dirname "$0")/.."

MODEL_ID="${1:-m-24496b7d96e146b691b196252965295b}"
TAG="${2:-classifier-v2}"
REL="mlruns/models/$MODEL_ID/artifacts"          # path inside services/ml-service/artifacts
SRC="services/ml-service/artifacts/$REL"
OUT="$(mktemp -d)/resolveiq-$TAG.tar.gz"
[ -f "$SRC/MLmodel" ] || { echo "no MLflow model at $SRC" >&2; exit 1; }

tar --sort=name --mtime='2026-01-01 00:00Z' --owner=0 --group=0 --numeric-owner \
    -C services/ml-service/artifacts -cf - "$REL" | gzip -n -9 > "$OUT"
sha=$(sha256sum "$OUT" | cut -d' ' -f1)
printf '%s  %s\n%s\n' "$sha" "$(basename "$OUT")" "path=$REL" > config/classifier_model.sha256
echo "packed $(du -h "$OUT" | cut -f1) sha256=$sha"

if gh release view "$TAG" >/dev/null 2>&1; then
  gh release upload "$TAG" "$OUT" --clobber
else
  gh release create "$TAG" "$OUT" --title "Classifier $TAG (TF-IDF + logistic regression)" \
    --notes "Registered MLflow model resolveiq-complaint-classifier, trained on the public CFPB snapshot (see README). SHA-256: $sha. Fetch with scripts/fetch_model.sh."
fi
echo "published $TAG; commit config/classifier_model.sha256"
