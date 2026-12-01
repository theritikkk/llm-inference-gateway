#!/usr/bin/env bash
# Apply the real admin token and API key to the cluster without ever writing
# them into a tracked manifest.
#
#   ADMIN_TOKEN=... API_KEY_JSON=... bash scripts/set_secrets.sh
#
# Values are read from .local/admin.token and .local/api.key when present.
set -euo pipefail
NS=llm-gateway
ADMIN="${ADMIN_TOKEN:-$(cat .local/admin.token 2>/dev/null || true)}"
KEY="${API_KEY:-$(cat .local/api.key 2>/dev/null || true)}"

if [ -z "$ADMIN" ] || [ -z "$KEY" ]; then
  echo "need ADMIN_TOKEN and API_KEY (or .local/admin.token and .local/api.key)" >&2
  exit 1
fi

KEYS_JSON=$(python3 -c '
import json, sys
key = sys.argv[1]
print(json.dumps([{
  "api_key": key,
  "tenant": "acme",
  "rpm": 600000,
  "tpm": 200000000,
  "request_burst": 5000,
  "token_burst": 100000000,
  "hosted_calls_per_min": 600,
}]))
' "$KEY")

kubectl -n "$NS" create secret generic gateway-secrets \
  --from-literal=GATEWAY_ADMIN_TOKEN="$ADMIN" \
  --from-literal=GATEWAY_API_KEYS="$KEYS_JSON" \
  --from-literal='GATEWAY_MODEL_PRICING={"local":{"input_per_mtok":0.15,"output_per_mtok":0.60},"mock-local":{"input_per_mtok":0.15,"output_per_mtok":0.60}}' \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" rollout restart deploy/gateway
kubectl -n "$NS" rollout status deploy/gateway --timeout=300s
echo "secrets applied from .local/; restart complete"
