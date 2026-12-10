#!/usr/bin/env bash
# Verify-before-serving: a local LLM checks each candidate hit from the
# cache-safety run (bge-small, the deployed embedder) before it is served.
#   VERIFIERS="qwen2.5:0.5b qwen2.5:3b" bash scripts/paper_verify.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
export PYTHONPATH=src:.
SRC="${SRC:-bench/results/paper/cache_safety}"
OUT="${OUT:-bench/results/paper/verify}"
EMB="${EMB:-fastembed_BAAI_bge-small-en-v1.5}"
for model in ${VERIFIERS:-qwen2.5:0.5b qwen2.5:3b gemma3:4b}; do
  for ds in ${DATASETS:-qqp paws}; do
    echo "==> $ds / $model"
    "$PY" -m bench.paper.verify "$SRC/$ds/$EMB" --model "$model" \
      --concurrency "${CONCURRENCY:-4}" --out "$OUT/$ds/${model//:/_}"
  done
done
