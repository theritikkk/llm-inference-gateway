#!/usr/bin/env bash
# Start the fake backend and the gateway for one run, wait until both answer,
# and leave their pids in $OUT/pids. Stop them with `stack.sh stop $OUT`.
#   OUT=dir SLOTS=100 MAXC=100 QUEUE_JSON='"admission":"queue"' stack.sh start
# Everything not set here is the gateway's default.
set -euo pipefail
cd "$(dirname "$0")/../.."
PY="${PYTHON:-.venv/bin/python}"
cmd="${1:-start}"
OUT="${OUT:-${2:-}}"
[ -n "$OUT" ] || { echo "set OUT" >&2; exit 2; }

if [ "$cmd" = stop ]; then
  if [ -f "$OUT/pids" ]; then
    # shellcheck disable=SC2046  # one pid per line, split on purpose
    kill $(cat "$OUT/pids") 2>/dev/null || true
  fi
  sleep 1
  rm -f "$OUT/pids"
  exit 0
fi

mkdir -p "$OUT"
BE_PORT="${BE_PORT:-9200}"
GW_PORT="${GW_PORT:-8090}"
SLOTS="${SLOTS:-100}"
TOKENS="${TOKENS:-100}"
INTERVAL="${INTERVAL:-0.1}"
TTFT="${TTFT:-0.1}"
MAXC="${MAXC:-100}"
# Extra backend fields for the gateway config, e.g. '"admission":"queue"' or
# '"admission":"queue","max_queue":200'.
QUEUE_JSON="${QUEUE_JSON:-\"admission\":\"queue\"}"

"$PY" experiments/overload_queue/fake_backend.py --port "$BE_PORT" --slots "$SLOTS" \
  --tokens "$TOKENS" --interval "$INTERVAL" --ttft "$TTFT" --log "$OUT/backend.jsonl" \
  >"$OUT/backend.out" 2>&1 &
echo $! >"$OUT/pids"

BACKENDS="[{\"name\":\"fake\",\"kind\":\"openai\",\"hosted\":false,\"base_url\":\"http://127.0.0.1:$BE_PORT\",\"models\":{\"*\":\"fake\"},\"max_concurrency\":$MAXC,$QUEUE_JSON,\"first_token_timeout_s\":30,\"stream_idle_timeout_s\":30,\"health_path\":\"/health\"}]"
echo "$BACKENDS" >"$OUT/gateway_backends.json"
# Cache off (and a no-dependency embedder so nothing loads), tenant limits far
# above any load in this experiment so 429s cannot hide the effect.
GATEWAY_BACKENDS="$BACKENDS" \
GATEWAY_CACHE_ENABLED=0 GATEWAY_EMBEDDING_PROVIDER=hashing \
GATEWAY_REDIS_URL="${REDIS_URL:-redis://127.0.0.1:6390/5}" \
GATEWAY_API_KEYS='[{"api_key":"sk-exp-overload","tenant":"exp","rpm":100000000,"tpm":100000000000,"request_burst":10000000,"token_burst":100000000000}]' \
GATEWAY_LOG_LEVEL=WARNING \
  "$PY" -m uvicorn gateway.asgi:app --app-dir src --port "$GW_PORT" --log-level warning \
  --backlog 4096 --timeout-keep-alive 5 \
  >"$OUT/gateway.log" 2>&1 &
echo $! >>"$OUT/pids"

for _ in $(seq 1 60); do
  curl -fsS "http://127.0.0.1:$BE_PORT/health" >/dev/null 2>&1 &&
    curl -fsS "http://127.0.0.1:$GW_PORT/readyz" >/dev/null 2>&1 && exit 0
  sleep 0.5
done
echo "stack did not come up" >&2
exit 1
