#!/usr/bin/env bash
# GPTCache baseline on the cache-safety pairs (its own venv: old pins).
#   bash scripts/paper_gptcache.sh
set -euo pipefail
cd "$(dirname "$0")/.."
VENV=.local/gptcache-venv
if [ ! -x "$VENV/bin/python" ]; then
  uv venv -q -p 3.11 "$VENV"
  VIRTUAL_ENV="$VENV" uv pip install -q gptcache==0.1.44 onnxruntime faiss-cpu "numpy<2" \
    "transformers<5" "huggingface-hub<1" sentencepiece sqlalchemy cachetools
fi
SRC="${SRC:-bench/results/paper/cache_safety}"
OUT="${OUT:-bench/results/paper/gptcache}"
for ds in ${DATASETS:-qqp paws}; do
  echo "==> $ds"
  "$VENV/bin/python" -m bench.paper.gptcache_baseline score \
    --pairs "$SRC/$ds/fastembed_BAAI_bge-small-en-v1.5" --out "$OUT/$ds" \
    ${SAMPLE:+--sample-per-split "$SAMPLE"}
  PYTHONPATH=src:. .venv/bin/python -m bench.paper.gptcache_baseline report "$OUT/$ds"
done
