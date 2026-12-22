#!/usr/bin/env bash
# Start / stop the Ollama server and the gateway for experiment 2.
#
#   OUT=dir MODEL=llama3.2:3b stack.sh start
#   OUT=dir stack.sh stop
#
# Ollama runs with one request slot and one loaded model, so a request never
# shares the GPU and the KV cache is sized for one 20k-token context. The
# gateway has one Ollama backend with num_ctx 20480 (the same value the direct
# client sends, so the model is never reloaded between the two), the cache on
# with the local BAAI/bge-small-en-v1.5 embedder, and timeouts long enough for
# a 16k-token prefill on the 8B model.
set -euo pipefail
cd "$(dirname "$0")/../.."
CMD="${1:-}"
OUT="${OUT:?set OUT}"
PY="${PYTHON:-.venv/bin/python}"
OLLAMA_PORT="${OLLAMA_PORT:-11434}"
GW_PORT="${GW_PORT:-8091}"
NUM_CTX="${NUM_CTX:-20480}"

if [[ "$CMD" == "stop" ]]; then
  if [[ -f "$OUT/pids" ]]; then
    while read -r pid; do kill "$pid" 2>/dev/null || true; done <"$OUT/pids"
    rm -f "$OUT/pids"
  fi
  exit 0
fi
[[ "$CMD" == "start" ]] || { echo "usage: stack.sh start|stop" >&2; exit 2; }
MODEL="${MODEL:?set MODEL}"
mkdir -p "$OUT"

if curl -fsS "http://127.0.0.1:$OLLAMA_PORT/api/version" >/dev/null 2>&1; then
  echo "an Ollama server is already listening on $OLLAMA_PORT; stop it first" >&2
  exit 1
fi
OLLAMA_HOST="127.0.0.1:$OLLAMA_PORT" OLLAMA_NUM_PARALLEL=1 OLLAMA_MAX_LOADED_MODELS=1 \
OLLAMA_KEEP_ALIVE=60m \
  ollama serve >"$OUT/ollama.log" 2>&1 &
echo $! >"$OUT/pids"
for _ in $(seq 1 60); do
  curl -fsS "http://127.0.0.1:$OLLAMA_PORT/api/version" >/dev/null 2>&1 && break
  sleep 0.5
done

BACKENDS="[{\"name\":\"ollama\",\"kind\":\"ollama\",\"base_url\":\"http://127.0.0.1:$OLLAMA_PORT\",\"models\":{\"*\":\"$MODEL\"},\"options\":{\"num_ctx\":$NUM_CTX},\"max_concurrency\":1,\"admission\":\"queue\",\"queue_timeout_s\":900,\"first_token_timeout_s\":900,\"stream_idle_timeout_s\":120}]"
echo "$BACKENDS" >"$OUT/gateway_backends.json"
GATEWAY_BACKENDS="$BACKENDS" \
GATEWAY_CACHE_ENABLED=1 GATEWAY_EMBEDDING_PROVIDER=fastembed HF_HUB_OFFLINE=1 \
GATEWAY_REDIS_URL="${REDIS_URL:-redis://127.0.0.1:6390/6}" \
GATEWAY_API_KEYS='[{"api_key":"sk-exp-promptlen","tenant":"exp2","rpm":100000000,"tpm":100000000000,"request_burst":10000000,"token_burst":100000000000}]' \
GATEWAY_LOG_LEVEL=WARNING \
  "$PY" -m uvicorn gateway.asgi:app --app-dir src --port "$GW_PORT" --log-level warning \
  >"$OUT/gateway.log" 2>&1 &
echo $! >>"$OUT/pids"
for _ in $(seq 1 120); do
  curl -fsS "http://127.0.0.1:$GW_PORT/readyz" >/dev/null 2>&1 && exit 0
  sleep 0.5
done
echo "gateway did not come up" >&2
exit 1
