#!/usr/bin/env bash
# Run experiment 2 for each model: a fresh Ollama and gateway per model (so no
# prompt cached by an earlier run can be reused), then the prompt-length runs
# and the output-length sweep. Each run has its own random seed, so no prompt
# text repeats across runs.
#   RESULTS=experiments/prompt_length/results MODELS="llama3.2:3b llama3.1:8b" run_all.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
PY="${PYTHON:-.venv/bin/python}"
RESULTS="${RESULTS:-experiments/prompt_length/results}"
MODELS="${MODELS:-llama3.2:3b llama3.1:8b}"
seed=20261222
for model in $MODELS; do
  out="$RESULTS/${model//:/_}"
  mkdir -p "$out"
  if [[ "$(pmset -g | awk '/lowpowermode/{print $2}')" != "0" ]]; then
    echo "Low Power Mode is on; refusing to measure" >&2; exit 1
  fi
  OUT="$out" bash experiments/prompt_length/stack.sh stop
  OUT="$out" MODEL="$model" bash experiments/prompt_length/stack.sh start
  for mode in main outputs; do
    seed=$((seed + 1))
    if [[ "$mode" == main ]]; then
      "$PY" experiments/prompt_length/bench.py main --model "$model" --out "$out" --seed "$seed" --reps 5
    else
      "$PY" experiments/prompt_length/bench.py outputs --model "$model" --out "$out" --seed "$seed" \
        --reps 3 --lengths 1024,8192
    fi
  done
  OUT="$out" bash experiments/prompt_length/stack.sh stop
done
echo ALL DONE
