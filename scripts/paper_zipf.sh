#!/usr/bin/env bash
# Phase 6: Zipf-skewed open-model traffic (k6) against the gateway + Redis, with
# a mock upstream calibrated to the measured gemma3:4b TTFT and decode speed.
#   RATE=1 TIME_UNIT=2s DURATION=10m SKEWS="0.8 1.0 1.2" bash scripts/paper_zipf.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
PORT="${PORT:-8088}"
SEED="${SEED:-20261210}"
OUT="${OUT:-bench/results/paper/zipf}"
PROMPTS="${PROMPTS:-.local/paper/qqp_prompts.json}"
REDIS_URL="${REDIS_URL:-redis://127.0.0.1:6390/2}"
CALIB_SRC="${CALIB_SRC:-bench/results/real_model/real_model_requests.jsonl}"
export PYTHONPATH=src:.
# Offered load must stay below service capacity or every number measures the
# queue: capacity ~= SLOTS / (TTFT + TOKENS / tokens_per_sec). With gemma3:4b's
# measured 1.6 s TTFT and 4.5 tok/s per stream, 32 slots and 128 tokens give
# ~1 req/s; the default 1 request per 2 s keeps utilisation under ~50%.
SLOTS="${SLOTS:-32}"
RATE="${RATE:-1}"
TIME_UNIT="${TIME_UNIT:-2s}"
DURATION="${DURATION:-10m}"
mkdir -p "$OUT" .local/paper

[ -f "$PROMPTS" ] || "$PY" -m bench.paper.zipf prep --out "$PROMPTS" --n "${POOL:-2000}" --seed "$SEED"
CALIB=$("$PY" -m bench.paper.zipf calibrate "$CALIB_SRC")
echo "mock calibration from $CALIB_SRC: $CALIB"
TTFT=$(echo "$CALIB" | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["ttft_ms"])')
JIT=$(echo "$CALIB" | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["ttft_jitter_ms"])')
TPS=$(echo "$CALIB" | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["tokens_per_sec"])')

pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT
"$PY" -m bench.mock_upstream --port 9101 --name local --ttft-ms "$TTFT" --ttft-jitter-ms "$JIT" \
  --tokens-per-sec "$TPS" --max-concurrency "$SLOTS" --token-count "${TOKENS:-128}" >"$OUT/mock.log" 2>&1 &
pids+=($!)
BACKENDS='[{"name":"local-sim","kind":"ollama","base_url":"http://127.0.0.1:9101","models":{"*":"mock-local"},"priority":0,"max_concurrency":'"$SLOTS"',"admission":"queue","first_token_timeout_s":300,"stream_idle_timeout_s":300,"health_path":"/health"}]'
GATEWAY_BACKENDS="$BACKENDS" GATEWAY_REDIS_URL="$REDIS_URL" GATEWAY_EMBEDDING_PROVIDER=fastembed \
GATEWAY_API_KEYS='[{"api_key":"sk-dev-acme","tenant":"acme","rpm":600000,"tpm":2000000000,"request_burst":100000,"token_burst":1000000000}]' \
GATEWAY_LOG_LEVEL=WARNING "$PY" -m uvicorn gateway.asgi:app --app-dir src --port "$PORT" --log-level warning \
  >"$OUT/gateway.log" 2>&1 &
pids+=($!)
for _ in $(seq 1 120); do curl -fsS "http://127.0.0.1:$PORT/readyz" >/dev/null 2>&1 && break; sleep 1; done

upstream_total() {
  curl -fsS "http://127.0.0.1:$PORT/metrics" |
    awk '/^gateway_upstream_requests_total.*outcome="attempt"/ {s += $NF} END {print s + 0}'
}

"$PY" -c "from bench.paper import meta; from pathlib import Path; meta.write(Path('$OUT'), meta.collect(phase='zipf', seed=$SEED, redis_url='$REDIS_URL', config={'rate': '$RATE per $TIME_UNIT', 'slots': $SLOTS, 'tokens': ${TOKENS:-128}, 'duration': '$DURATION', 'skews': '${SKEWS:-0.8 1.0 1.2}', 'pool': ${POOL:-2000}, 'mock': $CALIB, 'calibrated_from': '$CALIB_SRC'}))"

for s in ${SKEWS:-0.8 1.0 1.2}; do
  dir="$OUT/s$s"
  mkdir -p "$dir"
  before=$(upstream_total)
  echo "==> s=$s rate=$RATE per $TIME_UNIT duration=$DURATION slots=$SLOTS"
  k6 run --quiet -e BASE="http://127.0.0.1:$PORT" -e PROMPTS="$(cd "$(dirname "$PROMPTS")" && pwd)/$(basename "$PROMPTS")" -e S="$s" \
    -e RATE="$RATE" -e TIME_UNIT="$TIME_UNIT" -e DURATION="$DURATION" -e MAX_TOKENS="${TOKENS:-128}" -e SEED="$SEED" -e RUN_TAG="zipf-$SEED-s$s" \
    -e SUMMARY="$dir/k6_summary.json" --out json="$dir/k6_points.jsonl" bench/paper/k6/zipf.js \
    >"$dir/k6_stdout.txt" 2>&1 || true
  after=$(upstream_total)
  gzip -f "$dir/k6_points.jsonl"
  "$PY" -m bench.paper.zipf summarize "$dir" --upstream-delta "$((after - before))"
done
