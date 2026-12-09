#!/usr/bin/env bash
# Phase 5 extension: the real-model benchmark for more models, repeated.
# Each repetition gets its own seed (prompt order) and its own cache namespace
# (real_model.py names namespaces by run id), against Redis.
#   MODELS="qwen2.5:3b llama3.2:3b" REPS=5 MAX_TOKENS=256 bash scripts/paper_models.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
OUT="${OUT:-bench/results/paper/models}"
BASE_SEED="${SEED:-20261210}"
export PYTHONPATH=src:.

for model in ${MODELS:-qwen2.5:3b llama3.2:3b}; do
  for rep in $(seq 1 "${REPS:-5}"); do
    seed=$((BASE_SEED + rep))
    dir="$OUT/${model//:/_}/rep$rep"
    if [ -f "$dir/real_model.json" ]; then echo "skip $dir (done)"; continue; fi
    mkdir -p "$dir"
    echo "==> $model rep $rep seed $seed"
    "$PY" -c "from bench.paper import meta; from pathlib import Path; meta.write(Path('$dir'), meta.collect(phase='models', seed=$seed, redis_url='${GATEWAY_REDIS_URL:-redis://127.0.0.1:6390/0}', ollama=['$model'], config={'max_tokens': ${MAX_TOKENS:-256}, 'concurrency': ${CONCURRENCY:-4}, 'rep': $rep}))"
    OLLAMA_MODEL="$model" OUT="$dir" GATEWAY_REDIS_URL="${GATEWAY_REDIS_URL:-redis://127.0.0.1:6390/0}" \
      MAX_TOKENS="${MAX_TOKENS:-256}" CONCURRENCY="${CONCURRENCY:-4}" OLLAMA_CONCURRENCY="${CONCURRENCY:-4}" \
      bash scripts/real_bench.sh --seed "$seed"
  done
done
"$PY" -m bench.paper.models_aggregate "$OUT"
