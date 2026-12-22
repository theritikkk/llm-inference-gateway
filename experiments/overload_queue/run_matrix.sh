#!/usr/bin/env bash
# Run every scenario REPS times, each on a freshly started backend + gateway.
#   VARIANT=baseline REPS=3 SCENARIOS="burst_unlimited steady" \
#     RESULTS=/abs/path/results bash run_matrix.sh
# VARIANT is a label for the gateway code under test (the README records the
# commit). Scenario -> gateway backend fields and load schedule:
#   burst_unlimited  max_queue unset (unlimited)       1,000 at once
#   burst_q200       "max_queue":200                   1,000 at once
#   steady           (QUEUE_JSON as given)             5, 10, 20, 100, 5 req/s x 120 s
#   *_wait15         max_wait_s 15 (refuse when the expected wait is longer)
#   *_hint10         expected_service_s 10 (cold-start guess)
#   steady_q200      "max_queue":200                   same schedule
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE/../.."
PY="${PYTHON:-.venv/bin/python}"
VARIANT="${VARIANT:?set VARIANT}"
RESULTS="${RESULTS:-$HERE/results}"
REPS="${REPS:-3}"
SCENARIOS="${SCENARIOS:-burst_unlimited steady}"
EXTRA_JSON="${EXTRA_JSON:-}"  # more backend fields for every scenario, e.g. ,"cancel_on_disconnect":true

for sc in $SCENARIOS; do
  case "$sc" in
    burst_unlimited) Q='"admission":"queue"'; SCHED="burst:1000" ;;
    burst_q200) Q='"admission":"queue","max_queue":200'; SCHED="burst:1000" ;;
    steady) Q='"admission":"queue"'; SCHED="steady:5x120,10x120,20x120,100x120,5x120" ;;
    steady_q200) Q='"admission":"queue","max_queue":200'; SCHED="steady:5x120,10x120,20x120,100x120,5x120" ;;
    burst_wait15) Q='"admission":"queue","max_wait_s":15'; SCHED="burst:1000" ;;
    burst_wait15_hint10) Q='"admission":"queue","max_wait_s":15,"expected_service_s":10'; SCHED="burst:1000" ;;
    steady_wait15) Q='"admission":"queue","max_wait_s":15'; SCHED="steady:5x120,10x120,20x120,100x120,5x120" ;;
    *) echo "unknown scenario $sc" >&2; exit 2 ;;
  esac
  for rep in $(seq 1 "$REPS"); do
    OUT="$RESULTS/$VARIANT/$sc/rep$rep"
    if [ -f "$OUT/loadgen_meta.json" ]; then echo "skip $OUT"; continue; fi
    rm -rf "$OUT"
    mkdir -p "$OUT"
    redis-cli -p 6390 -n 5 flushdb >/dev/null
    OUT="$OUT" QUEUE_JSON="$Q$EXTRA_JSON" bash "$HERE/stack.sh" start
    echo "$(date '+%F %T') $VARIANT $sc rep$rep"
    "$PY" "$HERE/loadgen.py" --url http://127.0.0.1:8090 --backend http://127.0.0.1:9200 \
      --schedule "$SCHED" --deadline 30 --tail 10 --seed "$((20261222 + rep))" \
      --run "$sc-$rep" --out "$OUT" | tee "$OUT/outcomes.txt"
    curl -fsS http://127.0.0.1:8090/metrics >"$OUT/gateway_metrics_end.txt" || true
    OUT="$OUT" bash "$HERE/stack.sh" stop
    "$PY" - "$OUT" <<'PY'
import json, platform, subprocess, sys
out = sys.argv[1]
def sh(c):
    try:
        return subprocess.run(c, shell=True, capture_output=True, text=True).stdout.strip()
    except Exception:
        return None
json.dump({
    "commit": sh("git rev-parse HEAD"),
    "dirty": bool(sh("git status --porcelain -- src")),
    "python": platform.python_version(),
    "machine": sh("sysctl -n machdep.cpu.brand_string") + ", " + sh("sysctl -n hw.ncpu") + " cores, "
               + str(int(sh("sysctl -n hw.memsize")) // 2**30) + " GB",
    "macos": sh("sw_vers -productVersion"),
    "somaxconn": sh("sysctl -n kern.ipc.somaxconn"),
    "on_ac_power": "AC Power" in (sh("pmset -g batt") or ""),
}, open(f"{out}/run_meta.json", "w"), indent=1)
PY
    gzip -f "$OUT/requests.jsonl" "$OUT/backend.jsonl"
    sleep 3
  done
done
