#!/usr/bin/env bash
# Phase 7: fault injection through toxiproxy under steady load.
#   WORKERS=8 FAULT_S=30 RECOVER_S=30 bash scripts/paper_faults.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
OUT="${OUT:-bench/results/paper/faults}"
export PYTHONPATH=src:.
mkdir -p "$OUT"
command -v toxiproxy-server >/dev/null || { echo "toxiproxy-server not installed (brew install toxiproxy)" >&2; exit 1; }

pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT
toxiproxy-server -host 127.0.0.1 -port 8474 >"$OUT/toxiproxy.log" 2>&1 &
pids+=($!)
for _ in $(seq 1 20); do curl -fsS http://127.0.0.1:8474/version >/dev/null 2>&1 && break; sleep 0.25; done
"$PY" -m bench.paper.faults setup

"$PY" -m bench.mock_upstream --port 9101 --name local >"$OUT/mock-local.log" 2>&1 &
pids+=($!)
"$PY" -m bench.mock_upstream --port 9102 --name hosted >"$OUT/mock-hosted.log" 2>&1 &
pids+=($!)
EMBEDDING_WINDOW_MS=4 "$PY" services/embedding/main.py --port 8100 >"$OUT/embedding.log" 2>&1 &
pids+=($!)
for _ in $(seq 1 120); do curl -fsS http://127.0.0.1:8100/readyz >/dev/null 2>&1 && break; sleep 1; done

# Everything the gateway talks to goes through toxiproxy.
BACKENDS='[
 {"name":"local-sim","kind":"ollama","base_url":"http://127.0.0.1:29101","models":{"*":"mock-local"},"priority":0,"max_concurrency":16,"admission":"spill","first_token_timeout_s":5,"stream_idle_timeout_s":3,"health_path":"/health"},
 {"name":"hosted-sim","kind":"openai","base_url":"http://127.0.0.1:29102","api_key":"mock-key","models":{"*":"mock-hosted"},"priority":10,"max_concurrency":16,"admission":"queue","first_token_timeout_s":5,"stream_idle_timeout_s":3,"health_path":"/health"}]'
GATEWAY_BACKENDS="$BACKENDS" GATEWAY_REDIS_URL=redis://127.0.0.1:26390/3 \
GATEWAY_EMBEDDING_PROVIDER=remote GATEWAY_EMBEDDING_URL=http://127.0.0.1:28100 \
GATEWAY_API_KEYS='[{"api_key":"sk-dev-acme","tenant":"acme","rpm":600000,"tpm":2000000000,"request_burst":100000,"token_burst":1000000000}]' \
GATEWAY_LOG_LEVEL=WARNING "$PY" -m uvicorn gateway.asgi:app --app-dir src --port 8088 --log-level warning \
  >"$OUT/gateway.log" 2>&1 &
pids+=($!)
for _ in $(seq 1 60); do curl -fsS http://127.0.0.1:8088/readyz >/dev/null 2>&1 && break; sleep 1; done
curl -fsS http://127.0.0.1:8088/readyz

"$PY" -m bench.paper.faults run --out "$OUT" --workers "${WORKERS:-8}" \
  --fault-s "${FAULT_S:-30}" --recover-s "${RECOVER_S:-30}" ${ONLY:+--only $ONLY}
