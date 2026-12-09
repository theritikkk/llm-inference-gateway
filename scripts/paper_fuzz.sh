#!/usr/bin/env bash
# Phase 1: fuzz the API from its own OpenAPI schema (schemathesis), against the
# gateway with in-process fakes. Every 5xx or schema violation is a finding.
#   MAX_EXAMPLES=200 bash scripts/paper_fuzz.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
PORT="${PORT:-8090}"
SEED="${SEED:-20261210}"
OUT="${OUT:-bench/results/paper/fuzz}"
mkdir -p "$OUT"

PYTHONPATH=src:. "$PY" -m bench.paper.fuzz_server --port "$PORT" >"$OUT/server.log" 2>&1 &
SRV=$!
trap 'kill $SRV 2>/dev/null || true' EXIT
for _ in $(seq 1 60); do curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break; sleep 0.5; done

PYTHONPATH=src:. "$PY" -c "from bench.paper import meta; meta.write(__import__('pathlib').Path('$OUT'), meta.collect(phase='fuzz', seed=$SEED, config={'max_examples': ${MAX_EXAMPLES:-200}, 'mode': 'all'}))"

set +e
.venv/bin/st run "http://127.0.0.1:$PORT/openapi.json" \
  --checks all --mode all --seed "$SEED" --max-examples "${MAX_EXAMPLES:-200}" \
  --workers 1 --continue-on-failure \
  -H "authorization: Bearer sk-test" -H "x-admin-token: test-admin" \
  --report junit,ndjson --report-dir "$OUT" | tee "$OUT/st_run.txt"
status=${PIPESTATUS[0]}
set -e
echo "schemathesis exit status: $status (non-zero means findings; see $OUT/st_run.txt)"
