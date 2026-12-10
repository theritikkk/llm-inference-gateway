#!/usr/bin/env bash
# Phase 4: grade served cache hits. Local judge always; OpenAI judges only when
# OPENAI_API_KEY is set (hard stop at BUDGET_USD, default 4).
#   bash scripts/paper_judge.sh
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH=src:.
PY="${PYTHON:-.venv/bin/python}"
J="$PY -m bench.paper.judge"
# The key can live in a git-ignored file instead of the shell environment.
if [ -z "${OPENAI_API_KEY:-}" ] && [ -f .local/openai.env ]; then
  set -a
  # shellcheck disable=SC1091
  . .local/openai.env
  set +a
fi
$J items
$J generate --model "${ANSWER_MODEL:-gemma3:4b}"
$J run --judge "ollama:${LOCAL_JUDGE:-qwen2.5:7b}"
if [ -n "${OPENAI_API_KEY:-}" ]; then
  $J run --judge openai:gpt-4o-mini --budget-usd "${BUDGET_USD:-4}"
  $J run --judge openai:gpt-4o --sample "${STRONG_SAMPLE:-300}" --budget-usd "${BUDGET_USD:-4}"
else
  echo "OPENAI_API_KEY not set: skipping the API judges"
fi
$J label-page --n "${LABEL_N:-200}"
$J agree
