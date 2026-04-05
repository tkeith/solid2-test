#!/usr/bin/env bash
set -euo pipefail
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
cd /opt/monadic-src
REV="$(git --git-dir /opt/monadic-git/monadic.git rev-parse --short HEAD 2>/dev/null || git rev-parse --short HEAD 2>/dev/null || echo manual)"
TAG="$(date -u +%Y%m%d%H%M%S)-${REV}"
IMAGE="10.124.0.4:5000/monadic-web:${TAG}"
echo "[deploy] building ${IMAGE}"
docker build -t "${IMAGE}" .
docker push "${IMAGE}"
kubectl -n monadic set image deployment/monadic-web web="${IMAGE}"
kubectl -n monadic rollout status deployment/monadic-web --timeout=300s
echo "${IMAGE}" >/opt/monadic-src/.last_deployed_image
printf '[deploy] done: %s\n' "${IMAGE}"
