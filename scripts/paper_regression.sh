#!/usr/bin/env bash
# Regression run of the committed mock benchmarks after the review fixes.
# Writes to bench/results/regression-<date>/ and never touches the committed
# result files. The gateway runs on $PORT (default 8088) so it can coexist with
# anything already on 8080.
#   bash scripts/paper_regression.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
PORT="${PORT:-8088}"
OUT="${OUT:-bench/results/regression-$(date +%F)}"
export PYTHONPATH=src:.
mkdir -p "$OUT"
redis-cli -p 6390 ping >/dev/null

pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT
"$PY" -m bench.mock_upstream --port 9101 --name local --ttft-ms 110 --tokens-per-sec 70 --max-concurrency 64 >"$OUT/mock-local.log" 2>&1 &
pids+=($!)
"$PY" -m bench.mock_upstream --port 9102 --name hosted --ttft-ms 180 --tokens-per-sec 90 --max-concurrency 64 >"$OUT/mock-hosted.log" 2>&1 &
pids+=($!)
GATEWAY_BACKENDS_FILE=config/bench.json GATEWAY_REDIS_URL=redis://127.0.0.1:6390/0 \
GATEWAY_EMBEDDING_PROVIDER=fastembed GATEWAY_ADMIN_TOKEN=dev-admin-token GATEWAY_CACHE_THRESHOLD=0.84 \
GATEWAY_CACHE_MARGIN=0.0 GATEWAY_EMBED_BATCH_MAX=6 GATEWAY_EMBED_BATCH_WINDOW_MS=4 \
GATEWAY_LOG_LEVEL=WARNING GATEWAY_LOG_FORMAT=json \
  "$PY" -m uvicorn gateway.asgi:app --app-dir src --port "$PORT" --log-level warning >"$OUT/gateway.log" 2>&1 &
GW=$!
pids+=("$GW")
for _ in $(seq 1 120); do curl -fsS "http://127.0.0.1:$PORT/readyz" >/dev/null 2>&1 && break; sleep 1; done

"$PY" -c "from bench.paper import meta; from pathlib import Path; meta.write(Path('$OUT'), meta.collect(phase='regression', seed=7, redis_url='redis://127.0.0.1:6390/0', config={'compare_to': 'bench/results (committed)'}))"

echo "==> bench (3 reps)"
"$PY" -m bench.run_experiment --base-url "http://127.0.0.1:$PORT" --out "$OUT" --reps 3
kill "$GW"; wait "$GW" 2>/dev/null || true

echo "==> calibrate"
"$PY" bench/evaluate_cache.py --out "$OUT/calibration.md" --json "$OUT/calibration.json"
echo "==> sweep"
SWEEP_OUT="$OUT" "$PY" -m bench.threshold_sweep
echo "==> multi"
"$PY" bench/multi_instance.py --instances 2 --out "$OUT/multi_instance.json"
echo "==> embedder + embed-bench"
"$PY" services/embedding/main.py --port 8100 >"$OUT/embedding.log" 2>&1 &
EMB=$!
pids+=("$EMB")
for _ in $(seq 1 120); do curl -fsS http://127.0.0.1:8100/readyz >/dev/null 2>&1 && break; sleep 1; done
"$PY" bench/embed_bench.py --url http://127.0.0.1:8100 --out "$OUT/embed_bench.json"
