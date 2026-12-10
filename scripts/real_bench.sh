#!/usr/bin/env bash
# Real-model benchmark: gateway -> local Ollama, no mocks.
#
#   OLLAMA_MODEL=gemma3:4b bash scripts/real_bench.sh
#
# Starts a throwaway gateway on :8081 whose only backend is Ollama, runs
# bench/real_model.py (cache_off / cold / repeat over the 160-prompt corpus),
# writes bench/results/real_model/, and stops the gateway. Redis is used when
# GATEWAY_REDIS_URL is set; otherwise the in-process store is used.
set -euo pipefail
cd "$(dirname "$0")/.."

MODEL="${OLLAMA_MODEL:-gemma3:4b}"
OLLAMA_URL="${OLLAMA_URL:-http://127.0.0.1:11434}"
PORT="${PORT:-8081}"
PY="${PYTHON:-.venv/bin/python}"
OUT="${OUT:-bench/results/real_model}"

if ! curl -fsS "$OLLAMA_URL/api/tags" >/dev/null; then
  echo "Ollama is not reachable at $OLLAMA_URL (run: ollama serve)" >&2
  exit 1
fi
if ! grep -q "\"$MODEL\"" < <(curl -fsS "$OLLAMA_URL/api/tags"); then
  echo "model $MODEL is not pulled (run: ollama pull $MODEL)" >&2
  exit 1
fi

BACKENDS=$(cat <<JSON
[{"name": "ollama", "kind": "ollama", "base_url": "$OLLAMA_URL",
  "models": {"*": "$MODEL"}, "priority": 0, "max_concurrency": ${OLLAMA_CONCURRENCY:-4},
  "admission": "queue", "first_token_timeout_s": 120, "stream_idle_timeout_s": 120}]
JSON
)

mkdir -p .local
LOG=.local/real-bench-gateway.log
echo "==> gateway on :$PORT -> $MODEL"
GATEWAY_BACKENDS="$BACKENDS" \
GATEWAY_REDIS_URL="${GATEWAY_REDIS_URL:-}" \
GATEWAY_ADMIN_TOKEN="${GATEWAY_ADMIN_TOKEN:-dev-admin-token}" \
GATEWAY_API_KEYS='[{"api_key":"sk-dev-acme","tenant":"acme","rpm":600000,"tpm":200000000,"request_burst":5000,"token_burst":100000000}]' \
GATEWAY_EMBEDDING_PROVIDER="${GATEWAY_EMBEDDING_PROVIDER:-fastembed}" \
GATEWAY_CACHE_THRESHOLD="${GATEWAY_CACHE_THRESHOLD:-0.84}" \
GATEWAY_LOG_LEVEL=WARNING \
PYTHONPATH=src:. "$PY" -m uvicorn gateway.asgi:app --app-dir src --port "$PORT" \
  --log-level warning >"$LOG" 2>&1 &
GW=$!
trap 'kill $GW 2>/dev/null || true' EXIT

for _ in $(seq 1 60); do
  curl -fsS "http://127.0.0.1:$PORT/readyz" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "http://127.0.0.1:$PORT/readyz" >/dev/null || { echo "gateway did not start; see $LOG" >&2; exit 1; }

PYTHONPATH=src:. "$PY" -m bench.real_model \
  --base-url "http://127.0.0.1:$PORT" \
  --concurrency "${CONCURRENCY:-4}" \
  --max-tokens "${MAX_TOKENS:-64}" \
  --out "$OUT" "$@"
