#!/usr/bin/env bash
# Phase 8: the deploy/k8s stack on a 3-node kind cluster with local images.
# Gateway replicas 1, 2 and 4: cross-replica single-flight coalescing, hit rate,
# and availability while a gateway pod is killed mid-run. Deletes the cluster.
#   REPLICAS="1 2 4" bash scripts/paper_kind.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
CLUSTER="${CLUSTER:-llm-gw-paper}"
OUT="${OUT:-bench/results/paper/kind}"
NS=llm-gateway
REG=local.dkr.ecr.ap-south-1.amazonaws.com
CTX="kind-$CLUSTER"
export PYTHONPATH=src:.
mkdir -p "$OUT" .local/paper
k() { kubectl --context "$CTX" -n "$NS" "$@"; }
# Cache, single-flight and embedding counters from every gateway pod, so an odd
# hit rate can be traced to its cause (lookup budget, flight, store errors).
metrics() {
  for pod in $(k get pods -l app=gateway -o name); do
    echo "## $pod"
    k exec "$pod" -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/metrics').read().decode())" |
      grep -E '^gateway_(cache|singleflight|embed|upstream_requests)' || true
  done
}

cat >.local/paper/kind.yaml <<YAML
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
  - role: control-plane
    extraPortMappings:
      - { containerPort: 31622, hostPort: 31622, listenAddress: "127.0.0.1" }
      - { containerPort: 31623, hostPort: 31623, listenAddress: "127.0.0.1" }
  - role: worker
  - role: worker
    labels: { dedicated: aux }
YAML

grep -qx "$CLUSTER" < <(kind get clusters) || kind create cluster --name "$CLUSTER" --config .local/paper/kind.yaml --wait 120s
[ "${KEEP:-0}" = 1 ] || trap 'kind delete cluster --name "$CLUSTER"' EXIT

for spec in "llm-gateway:Dockerfile" "llm-embedding:services/embedding/Dockerfile" "llm-mock:Dockerfile.mock" "llm-bench:Dockerfile.bench"; do
  name="${spec%%:*}"
  file="${spec#*:}"
  docker build -q -t "$REG/$name:latest" -f "$file" . >/dev/null
  kind load docker-image --name "$CLUSTER" "$REG/$name:latest" >/dev/null
done

kubectl kustomize deploy/k8s |
  sed -e 's/REPLACE_WITH_AWS_ACCOUNT_ID/local/' -e 's/imagePullPolicy: Always/imagePullPolicy: IfNotPresent/' |
  kubectl --context "$CTX" apply -f - >"$OUT/apply.txt"
ADMIN=$(openssl rand -hex 16)
k create secret generic gateway-secrets \
  --from-literal=GATEWAY_ADMIN_TOKEN="$ADMIN" \
  --from-literal=GATEWAY_API_KEYS='[{"api_key":"sk-dev-acme","tenant":"acme","rpm":600000,"tpm":2000000000,"request_burst":100000,"token_burst":1000000000}]' \
  --dry-run=client -o yaml | kubectl --context "$CTX" apply -f - >/dev/null
# The HPA pins the replica count for the EKS measurement; remove it to scale by hand.
k delete hpa gateway --ignore-not-found >/dev/null
# LOOKUP_BUDGET_MS overrides the 500 ms cache-lookup budget: the kind embedder
# is CPU-starved, so the default budget measures overload, not the cache.
if [ -n "${LOOKUP_BUDGET_MS:-}" ]; then
  k set env deploy/gateway GATEWAY_CACHE_LOOKUP_BUDGET_MS="$LOOKUP_BUDGET_MS" >/dev/null
fi
k rollout restart deploy/gateway >/dev/null
for d in redis redis-cache mock-local embedding gateway; do k rollout status "deploy/$d" --timeout=600s; done
k get pods -o wide >"$OUT/pods.txt"

KIND_VERSION="$(kind version)" KUBECTL_VERSION="$(kubectl version --client 2>/dev/null | head -1)" \
  REPLICAS_LIST="${REPLICAS:-1 2 4}" OUT_DIR="$OUT" LOOKUP_BUDGET_MS="${LOOKUP_BUDGET_MS:-}" "$PY" - <<'PYEOF'
import os
from pathlib import Path

from bench.paper import meta

meta.write(Path(os.environ["OUT_DIR"]), meta.collect(phase="kind", seed=20261210, config={
    "cluster": "3 nodes (kind)",
    "replicas": os.environ["REPLICAS_LIST"],
    "kind": os.environ["KIND_VERSION"],
    "kubectl": os.environ["KUBECTL_VERSION"],
    "lookup_budget_ms": os.environ.get("LOOKUP_BUDGET_MS") or "500 (default)",
}))
PYEOF

for n in ${REPLICAS:-1 2 4}; do
  echo "==> gateway replicas=$n"
  k scale deploy/gateway --replicas="$n" >/dev/null
  k rollout status deploy/gateway --timeout=300s
  k exec deploy/redis-cache -- redis-cli FLUSHALL >/dev/null
  "$PY" -m bench.paper.kind_probe coalesce --replicas "$n" --out "$OUT" --bursts "${BURSTS:-20}" --n "${N:-16}"
  "$PY" -m bench.paper.kind_probe hitrate --replicas "$n" --out "$OUT" --requests "${REQUESTS:-400}"
  metrics >"$OUT/replicas$n/metrics.txt" 2>&1 || true
  k logs -l app=gateway --tail=-1 --prefix >"$OUT/replicas$n/gateway.log.txt" 2>&1 || true
  if [ "$n" -gt 1 ]; then
    ( sleep "${KILL_AT:-20}"; victim=$(k get pods -l app=gateway -o name | head -1)
      echo "killing $victim at t=${KILL_AT:-20}s" | tee "$OUT/replicas$n/kill.txt"
      k delete "$victim" --wait=false >/dev/null ) &
    "$PY" -m bench.paper.kind_probe steady --replicas "$n" --out "$OUT" --duration "${DURATION:-60}" --concurrency 8
    wait
  fi
done
k get pods -o wide >"$OUT/pods_after.txt"
