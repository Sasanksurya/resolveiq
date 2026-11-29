#!/usr/bin/env bash
# Download the classifier from its GitHub Release and verify the pinned SHA-256
# (config/classifier_model.sha256) before unpacking into services/ml-service/artifacts.
#
#   scripts/fetch_model.sh            # prints the CLASSIFIER_MODEL_PATH to use on the host
#
# Works without gh or a login: the repo is public, so the asset URL is plain HTTPS.
set -euo pipefail
cd "$(dirname "$0")/.."

PIN=config/classifier_model.sha256
REPO_SLUG="${REPO_SLUG:-Sasanksurya/resolveiq}"
read -r want file < "$PIN"
rel=$(sed -n 's/^path=//p' "$PIN")
tag="${file#resolveiq-}"; tag="${tag%.tar.gz}"
dest=services/ml-service/artifacts

if [ -f "$dest/$rel/MLmodel" ]; then
  echo "model already present: $dest/$rel"
else
  tmp=$(mktemp -d)
  curl -fsSL --retry 3 -o "$tmp/$file" "https://github.com/$REPO_SLUG/releases/download/$tag/$file"
  got=$(sha256sum "$tmp/$file" | cut -d' ' -f1)
  if [ "$got" != "$want" ]; then
    echo "SHA-256 mismatch for $file: got $got, want $want" >&2
    exit 1
  fi
  mkdir -p "$dest"
  tar -xzf "$tmp/$file" -C "$dest"
  echo "verified and unpacked $file (sha256 $got)"
fi
echo "CLASSIFIER_MODEL_PATH=$(pwd)/$dest/$rel"
