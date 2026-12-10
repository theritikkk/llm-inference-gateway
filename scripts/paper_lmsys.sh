#!/usr/bin/env bash
# Real-traffic redundancy on LMSYS-Chat-1M (gated: accept terms + hf auth login).
#   bash scripts/paper_lmsys.sh
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH=src:.
PY="${PYTHON:-.venv/bin/python}"
[ -f .local/paper/lmsys_prompts.json ] || "$PY" -m bench.paper.lmsys prep --n "${N:-20000}"
for e in ${EMBEDDERS:-fastembed:BAAI/bge-small-en-v1.5 fastembed:BAAI/bge-base-en-v1.5}; do
  "$PY" -m bench.paper.lmsys redundancy --embedder "$e"
done
