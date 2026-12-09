#!/usr/bin/env bash
# Phases 2-3: cache safety on PAWS and QQP, across embedders.
#   LIMIT=4000 bash scripts/paper_cache_safety.sh
# Ollama embedders run only when the model is pulled (ollama pull nomic-embed-text).
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
LIMIT="${LIMIT:-4000}"
SEED="${SEED:-20261210}"
EMBEDDERS="${EMBEDDERS:-fastembed:BAAI/bge-small-en-v1.5 fastembed:BAAI/bge-base-en-v1.5 fastembed:sentence-transformers/all-MiniLM-L6-v2 ollama:nomic-embed-text}"

for dataset in paws qqp; do
  for embedder in $EMBEDDERS; do
    if [[ $embedder == ollama:* ]] &&
      ! grep -q "\"${embedder#ollama:}" < <(curl -fsS http://127.0.0.1:11434/api/tags); then
      echo "skip $embedder: not pulled in Ollama"
      continue
    fi
    echo "==> $dataset / $embedder"
    PYTHONPATH=src:. "$PY" -m bench.paper.cache_safety \
      --dataset "$dataset" --embedder "$embedder" --limit "$LIMIT" --seed "$SEED"
  done
done
