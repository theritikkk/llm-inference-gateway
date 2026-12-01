#!/usr/bin/env bash
# Wait for two Ready nodes, then apply the stack and print the NLB.
set -euo pipefail
REGION=ap-south-1
NS=llm-gateway

echo "waiting for 2 Ready nodes in llm-gw-test ..."
for i in $(seq 1 60); do
  READY=$(kubectl get nodes --no-headers 2>/dev/null | grep -c ' Ready' || true)
  N=$(kubectl get nodes --no-headers 2>/dev/null | wc -l | tr -d ' ')
  echo "$(date +%H:%M:%S) nodes=$N ready=$READY"
  if [ "${READY:-0}" -ge 2 ]; then
    echo "nodes ready"
    break
  fi
  sleep 20
done

kubectl get nodes -o wide
echo "==> apply"
kubectl apply -f deploy/k8s/00-base.yaml
kubectl apply -f deploy/k8s/01-redis.yaml
kubectl apply -f deploy/k8s/04-mock.yaml
kubectl apply -f deploy/k8s/02-embedding.yaml
kubectl apply -f deploy/k8s/03-gateway.yaml

echo "==> rollout"
kubectl -n "$NS" rollout status deploy/mock-local --timeout=300s
kubectl -n "$NS" rollout status deploy/redis --timeout=300s || true
kubectl -n "$NS" rollout status deploy/embedding --timeout=600s
kubectl -n "$NS" rollout status deploy/gateway --timeout=600s

echo "==> pods"
kubectl -n "$NS" get pods -o wide
echo "==> svc"
kubectl -n "$NS" get svc gateway -o jsonpath='{.status.loadBalancer.ingress[0].hostname}{"\n"}'
