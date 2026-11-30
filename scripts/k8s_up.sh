#!/usr/bin/env bash
# Create the kind cluster with ingress-nginx and metrics-server (for the HPA).
# Safe to re-run. Delete it with: kind delete cluster --name resolveiq
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
INGRESS_VERSION=controller-v1.12.1
METRICS_VERSION=v0.7.2

kind get clusters | grep -qx resolveiq || kind create cluster --config deploy/kind/cluster.yaml --wait 120s
kubectl config use-context kind-resolveiq >/dev/null

kubectl apply -f "https://raw.githubusercontent.com/kubernetes/ingress-nginx/$INGRESS_VERSION/deploy/static/provider/kind/deploy.yaml" >/dev/null
# Small footprint for a laptop.
kubectl -n ingress-nginx set resources deploy/ingress-nginx-controller --requests=cpu=50m,memory=64Mi --limits=memory=256Mi >/dev/null

kubectl apply -f "https://github.com/kubernetes-sigs/metrics-server/releases/download/$METRICS_VERSION/components.yaml" >/dev/null
# kind's kubelet uses a self-signed certificate.
kubectl -n kube-system patch deploy metrics-server --type=json -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"},{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--metric-resolution=15s"}]' >/dev/null 2>&1 || true

kubectl -n ingress-nginx rollout status deploy/ingress-nginx-controller --timeout=180s
kubectl -n kube-system rollout status deploy/metrics-server --timeout=180s
echo "kind cluster 'resolveiq' ready; ingress on http://riq.localhost:8081"
