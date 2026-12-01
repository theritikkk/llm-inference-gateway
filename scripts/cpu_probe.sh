#!/usr/bin/env bash
# Peak CPU during a real 1-rep suite, sampled every 2 s from metrics-server.
# The 3-rep headline run is not instrumented, so this probe locates the
# binding constraint without perturbing the published artifacts.
#
# Usage: bash scripts/cpu_probe.sh
set -euo pipefail
NS=llm-gateway
BASE=http://gateway-lb.llm-gateway.svc
MOCK=http://mock-admin.llm-gateway.svc:9101
OUT=bench/results/eks
INTERVAL=2
KEY=$(cat .local/api.key)
ADMIN=$(cat .local/admin.token)
RUN_ID=${RUN_ID:-cpu-probe-$(date -u +%Y%m%dT%H%M%SZ)}
POD=$(kubectl -n "$NS" get pod -l app=bench -o jsonpath='{.items[0].metadata.name}')
if [ -z "$POD" ]; then
  echo "no bench pod" >&2
  exit 1
fi

echo "==> syncing benchmark client into $POD"
for f in bench/__init__.py bench/analysis.py bench/load.py bench/eks_load.py bench/corpus.py; do
  kubectl -n "$NS" cp "$f" "$POD:/app/$f" >/dev/null
done

CSV=$(mktemp "${TMPDIR:-/tmp}/cpu_probe.XXXXXX.csv")
echo "ts,pod,cpu_m" > "$CSV"
sampler() {
  local end=$(( $(date +%s) + 300 ))
  while [ "$(date +%s)" -lt "$end" ]; do
    kubectl -n "$NS" top pods --no-headers 2>/dev/null | awk -v ts="$(date +%s)" '
      { cpu=$2; gsub("m","",cpu); print ts "," $1 "," cpu }
    ' >> "$CSV" || true
    sleep "$INTERVAL"
  done
}
sampler &
SAMPLER=$!
cleanup() {
  kill "$SAMPLER" 2>/dev/null || true
  wait "$SAMPLER" 2>/dev/null || true
}
trap cleanup EXIT

echo "==> suite probe $RUN_ID"
rc=0
kubectl -n "$NS" exec "$POD" -- env PYTHONPATH=/app python -m bench.eks_load \
  --phase suite --reps 1 --base-url "$BASE" --mock-admin "$MOCK" \
  --concurrency 25 --prewarm 25 --api-key "$KEY" --admin-token "$ADMIN" \
  --expect-budget-ms 500 --budget-probes 6 \
  --system-tag "$RUN_ID" --out "/app/bench/results/$RUN_ID" || rc=$?
cleanup
trap - EXIT
if [ "$rc" -ne 0 ]; then
  echo "suite probe failed (exit $rc); no CPU artifact written" >&2
  exit "$rc"
fi

rm -rf "$OUT/cpu_probe_run"
mkdir -p "$OUT/cpu_probe_run"
kubectl -n "$NS" cp "$POD:/app/bench/results/$RUN_ID/." "$OUT/cpu_probe_run/" >/dev/null

python3 - "$CSV" "$OUT/cpu_probe.json" "$RUN_ID" "$INTERVAL" <<'PY'
import csv
import json
import sys

csv_path, out_path, run_id, interval = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
prefixes = ["gateway", "embedding", "bench", "mock-local", "redis-cache", "redis"]
limits = {"gateway": 500, "embedding": 1000, "bench": 700, "mock-local": 500}
peaks = {}
timestamps = set()
with open(csv_path, newline="") as fh:
    for row in csv.DictReader(fh):
        name = row["pod"]
        try:
            cpu = int(row["cpu_m"])
        except (TypeError, ValueError):
            continue
        timestamps.add(row["ts"])
        for prefix in prefixes:
            if name.startswith(prefix + "-"):
                peaks[prefix] = max(peaks.get(prefix, 0), cpu)
                break
payload = {
    "run_id": run_id,
    "interval_s": interval,
    "samples": len(timestamps),
    "peaks_m": peaks,
    "limits_m": {k: v for k, v in limits.items() if k in peaks},
    "source": "kubectl top pods during a separate 1-rep suite",
}
with open(out_path, "w") as fh:
    json.dump(payload, fh, indent=2, sort_keys=True)
    fh.write("\n")
print(json.dumps(payload, indent=2, sort_keys=True))
PY

echo "wrote $OUT/cpu_probe.json"
