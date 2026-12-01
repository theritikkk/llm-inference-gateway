#!/usr/bin/env bash
# Create the EKS test cluster. Idempotent-ish: skips if the cluster exists.
set -euo pipefail
REGION="${AWS_REGION:-ap-south-1}"
NAME="${CLUSTER_NAME:-llm-gw-test}"

ACCOUNT="${AWS_ACCOUNT:-$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)}"

if eksctl get cluster --region "$REGION" --name "$NAME" >/dev/null 2>&1; then
  echo "cluster $NAME already exists; updating kubeconfig"
  eksctl utils write-kubeconfig --cluster "$NAME" --region "$REGION"
  if [ -n "$ACCOUNT" ]; then
    kubectl config use-context "arn:aws:eks:$REGION:$ACCOUNT:cluster/$NAME"
  fi
  exit 0
fi
eksctl create cluster -f deploy/eksctl.yaml
