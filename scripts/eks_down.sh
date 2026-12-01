#!/usr/bin/env bash
# Delete the EKS test cluster and the ECR repositories created for it.
# Asks for confirmation unless FORCE=1.
set -euo pipefail
REGION="${AWS_REGION:-ap-south-1}"
NAME="${CLUSTER_NAME:-llm-gw-test}"

if [[ "${FORCE:-0}" != "1" ]]; then
  read -rp "Delete EKS cluster $NAME and ECR repos? type DELETE: " a
  [[ "$a" == "DELETE" ]] || { echo "abort"; exit 1; }
fi

echo "==> deleting k8s resources (best effort)"
kubectl delete namespace "$NAME" --ignore-not-found --timeout=60s 2>/dev/null || true
kubectl delete namespace llm-gateway --ignore-not-found --timeout=120s 2>/dev/null || true

echo "==> eksctl delete cluster"
eksctl delete cluster --name "$NAME" --region "$REGION" --wait

echo "==> ECR"
for repo in llm-gateway llm-embedding llm-mock llm-bench; do
  aws ecr delete-repository --repository-name "$repo" --region "$REGION" --force || true
done
echo "done"
