#!/usr/bin/env bash
# Build, push, and deploy the gateway stack to EKS.
# Assumes cluster llm-gw-test exists (make aws-up) and AWS creds are set.
set -euo pipefail

ACCOUNT="${AWS_ACCOUNT:-$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)}"
if [ -z "$ACCOUNT" ]; then
  echo "error: set AWS_ACCOUNT or configure AWS CLI credentials" >&2
  exit 1
fi
REGION="${AWS_REGION:-ap-south-1}"
REG="${ACCOUNT}.dkr.ecr.${REGION}.amazonaws.com"
NS=llm-gateway

echo "==> ensure ECR repos"
for repo in llm-gateway llm-embedding llm-mock llm-bench; do
  aws ecr describe-repositories --repository-names "$repo" --region "$REGION" >/dev/null 2>&1 \
    || aws ecr create-repository --repository-name "$repo" --region "$REGION" >/dev/null
done

echo "==> ECR login"
aws ecr get-login-password --region "$REGION" \
  | docker login --username AWS --password-stdin "$REG"

echo "==> buildx arm64"
docker buildx build --platform linux/arm64 \
  -t "$REG/llm-gateway:latest" --push .
docker buildx build --platform linux/arm64 \
  -f services/embedding/Dockerfile \
  -t "$REG/llm-embedding:latest" --push .
docker buildx build --platform linux/arm64 \
  -f Dockerfile.mock \
  -t "$REG/llm-mock:latest" --push .
docker buildx build --platform linux/arm64 \
  -f Dockerfile.bench \
  -t "$REG/llm-bench:latest" --push .

echo "==> kubectl apply"
kubectl apply -f deploy/k8s/00-base.yaml
kubectl apply -f deploy/k8s/01-redis.yaml
kubectl apply -f deploy/k8s/08-redis-cache.yaml
sed "s/REPLACE_WITH_AWS_ACCOUNT_ID/${ACCOUNT}/g" deploy/k8s/04-mock.yaml | kubectl apply -f -
kubectl apply -f deploy/k8s/06-mock-admin.yaml
sed "s/REPLACE_WITH_AWS_ACCOUNT_ID/${ACCOUNT}/g" deploy/k8s/02-embedding.yaml | kubectl apply -f -
sed "s/REPLACE_WITH_AWS_ACCOUNT_ID/${ACCOUNT}/g" deploy/k8s/03-gateway.yaml | kubectl apply -f -
kubectl apply -f deploy/k8s/05-gateway-lb.yaml
sed "s/REPLACE_WITH_AWS_ACCOUNT_ID/${ACCOUNT}/g" deploy/k8s/07-bench.yaml | kubectl apply -f -

if [ -f .local/admin.token ] && [ -f .local/api.key ]; then
  bash scripts/set_secrets.sh
fi

echo "==> rollout status"
kubectl -n "$NS" rollout status deploy/redis --timeout=180s || true
kubectl -n "$NS" rollout status deploy/redis-cache --timeout=180s || true
kubectl -n "$NS" rollout status deploy/mock-local --timeout=180s
kubectl -n "$NS" rollout status deploy/embedding --timeout=300s
kubectl -n "$NS" rollout status deploy/gateway --timeout=300s
kubectl -n "$NS" rollout status deploy/bench --timeout=180s

echo "==> gateway URL"
kubectl -n "$NS" get svc gateway -o jsonpath='{.status.loadBalancer.ingress[0].hostname}{"\n"}'
echo "==> pods"
kubectl -n "$NS" get pods -o wide
