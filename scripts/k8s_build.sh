#!/usr/bin/env bash
# Build the four production images for the kind cluster (tag riq-*:stage7).
#   scripts/k8s_build.sh            # build
#   scripts/k8s_build.sh --load     # build, then load them into the kind cluster "resolveiq"
# The classifier and the Hugging Face cache are copied into deploy/build/ (gitignored) and
# baked into riq-ml, so the cluster never downloads a model.
set -euo pipefail
cd "$(dirname "$0")/.."
TAG=${TAG:-stage7}
MAIN=${MAIN_CHECKOUT:-$HOME/projects/resolveiq}

model_rel=$(grep -E '^CLASSIFIER_MODEL_PATH=' .env | cut -d= -f2- | sed 's#^/srv/services/ml-service/##')
src="$MAIN/services/ml-service/$model_rel"
[ -f services/ml-service/$model_rel/MLmodel ] && src="services/ml-service/$model_rel"
[ -f "$src/MLmodel" ] || { echo "classifier not found at $src (run scripts/fetch_model.sh)" >&2; exit 1; }
rm -rf deploy/build/model deploy/build/hf && mkdir -p deploy/build/model deploy/build/hf
cp -a "$src/." deploy/build/model/
docker run --rm -v resolveiq_hf-cache:/src:ro -v "$PWD/deploy/build/hf:/dst" alpine:3.20 \
  sh -c 'cp -a /src/. /dst/ && chown -R '"$(id -u):$(id -g)"' /dst'

docker build -q -t riq-gateway:$TAG -f services/gateway-api/Dockerfile .
docker build -q -t riq-ml:$TAG --build-arg BAKE_MODELS=1 -f services/ml-service/Dockerfile .
docker build -q -t riq-mock-bank:$TAG services/mock-bank
docker build -q -t riq-frontend:$TAG frontend
# The nginx config is a template filled in at start; check it renders and parses.
docker run --rm -e BANK_API_KEY=check -e GATEWAY_URL=http://127.0.0.1:9 riq-frontend:$TAG \
  sh -c '/docker-entrypoint.sh nginx -t' >/dev/null 2>&1 || { echo "frontend nginx config is invalid" >&2; exit 1; }
docker images --format '{{.Repository}}:{{.Tag}} {{.Size}}' | grep ":$TAG"

if [ "${1:-}" = "--load" ]; then
  for i in riq-gateway riq-ml riq-mock-bank riq-frontend; do kind load docker-image "$i:$TAG" --name resolveiq; done
fi
