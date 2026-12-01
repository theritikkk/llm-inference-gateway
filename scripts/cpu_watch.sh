#!/usr/bin/env bash
# Sample per-pod CPU while a benchmark runs, so contention is visible.
# Usage: bash scripts/cpu_watch.sh <seconds> <out.csv>
set -euo pipefail
DURATION="${1:-120}"
OUT="${2:-/tmp/cpu.csv}"
NS=llm-gateway
echo "ts,pod,cpu_millicores,mem_mi" > "$OUT"
END=$(( $(date +%s) + DURATION ))
while [ "$(date +%s)" -lt "$END" ]; do
  kubectl -n "$NS" top pods --no-headers 2>/dev/null | awk -v ts="$(date +%s)" '
    { cpu=$2; mem=$3; gsub("m","",cpu); gsub("Mi","",mem); print ts "," $1 "," cpu "," mem }
  ' >> "$OUT" || true
  sleep 5
done
echo "wrote $OUT"
