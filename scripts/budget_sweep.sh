#!/usr/bin/env bash
# Sweep the semantic-lookup budget at the final configuration and keep
# artifacts for each point. Requires the bench pod and a running stack.
#
# The ConfigMap is the source of truth: patching the Deployment's env directly
# left the live process at 500 ms in an earlier sweep. After the rollout the
# load generator samples /admin/config several times and aborts unless every
# replica reports the expected budget. This script additionally records a live
# sample before the patch, after the rollout, and after the measurement, and
# refuses to publish a point whose recorded budget or flush state is wrong.
set -euo pipefail
NS=llm-gateway
BASE=http://gateway-lb.llm-gateway.svc
MOCK=http://mock-admin.llm-gateway.svc:9101
ROOT=bench/results/eks
KEY=$(cat .local/api.key)
ADMIN=$(cat .local/admin.token)
CONC=${CONC:-25}
BUDGETS=${BUDGETS:-"250 500 1000"}
RUN_ID=${RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)}
PY=${PY:-.venv/bin/python}
[ -x "$PY" ] || PY=python3

POD=$(kubectl -n "$NS" get pod -l app=bench -o jsonpath='{.items[0].metadata.name}')
if [ -z "$POD" ]; then
  echo "no bench pod; run make aws-deploy first" >&2
  exit 1
fi

echo "==> syncing benchmark client into $POD"
for f in bench/__init__.py bench/analysis.py bench/load.py bench/eks_load.py bench/corpus.py; do
  kubectl -n "$NS" cp "$f" "$POD:/app/$f" >/dev/null
done

config_budget() {
  kubectl -n "$NS" exec "$POD" -- env BASE_URL="$BASE" ADMIN_TOKEN="$ADMIN" \
    python -c 'import json,os,urllib.request; req=urllib.request.Request(os.environ["BASE_URL"]+"/admin/config",headers={"x-admin-token":os.environ["ADMIN_TOKEN"]}); print(json.load(urllib.request.urlopen(req,timeout=10))["cache"]["lookup_budget_ms"])'
}

expect_budget() {
  local actual
  actual=$(config_budget)
  if ! "$PY" - "$actual" "$1" <<'PY'
import sys
actual, expected = float(sys.argv[1]), float(sys.argv[2])
raise SystemExit(0 if abs(actual - expected) < 1e-6 else 1)
PY
  then
    echo "live budget is ${actual} ms, expected ${1} ms" >&2
    exit 3
  fi
  echo "$actual"
}

assert_artifact() {
  local dir="$1" expected="$2"
  "$PY" - "$dir/eks_phases.json" "$expected" <<'PY'
import json
import sys

path, expected = sys.argv[1], float(sys.argv[2])
payload = json.load(open(path))
meta = payload["meta"]
recorded = float(meta["lookup_budget_ms"])
if abs(recorded - expected) > 1e-6:
    raise SystemExit(f"{path}: recorded {recorded:g} ms, expected {expected:g} ms")
summary = payload["share"]["20"]["cache"]
flush = summary.get("flush") or {}
checks = {
    "entries_after_flush": 0,
    "aliases_after_flush": 0,
    "writer_drained": True,
    "writer_pending": 0,
    "cluster_writer_pending": 0,
    "clean": True,
}
for key, want in checks.items():
    got = flush.get(key)
    if got != want:
        raise SystemExit(f"{path}: flush {key}={got!r}, expected {want!r}")
start = summary.get("cache_entries_start") or 0
aliases = summary.get("cache_aliases_start") or 0
expected = summary.get("expected_start_entries") or 0
if start != expected or aliases != 0:
    raise SystemExit(
        f"{path}: start cache has {start} entries + {aliases} aliases, "
        f"expected exactly {expected} entries and 0 aliases"
    )
print(f"artifact ok: {recorded:g} ms, start entries "
      f"{start} (+{aliases} aliases), flush clean")
PY
}

restore_budget() {
  local rc=$?
  echo "==> restoring live budget to 500 ms"
  kubectl -n "$NS" patch configmap gateway-config --type merge \
    -p '{"data":{"GATEWAY_CACHE_LOOKUP_BUDGET_MS":"500"}}' >/dev/null || true
  kubectl -n "$NS" rollout restart deploy/gateway >/dev/null || true
  kubectl -n "$NS" rollout status deploy/gateway --timeout=300s >/dev/null || true
  echo "restored budget sample: $(config_budget || echo unknown) ms"
  exit "$rc"
}
trap restore_budget EXIT

for B in $BUDGETS; do
  echo "== budget ${B}ms =="
  before=$(config_budget)
  echo "live budget before patch: ${before} ms"

  kubectl -n "$NS" patch configmap gateway-config --type merge \
    -p "{\"data\":{\"GATEWAY_CACHE_LOOKUP_BUDGET_MS\":\"${B}\"}}" >/dev/null
  kubectl -n "$NS" rollout restart deploy/gateway >/dev/null
  kubectl -n "$NS" rollout status deploy/gateway --timeout=300s >/dev/null

  after=$(expect_budget "$B")
  echo "live budget after rollout: ${after} ms"

  REMOTE="/app/bench/results/budget_${B}_${RUN_ID}"
  ok=0
  for attempt in 1 2 3; do
    if kubectl -n "$NS" exec "$POD" -- env PYTHONPATH=/app python -m bench.eks_load \
      --phase share --shares 0.2 --arms cache --base-url "$BASE" \
      --mock-admin "$MOCK" --concurrency "$CONC" --prewarm "$CONC" --total 800 \
      --api-key "$KEY" --admin-token "$ADMIN" \
      --expect-budget-ms "$B" --budget-probes 8 \
      --system-tag "budget-${B}-${RUN_ID}" \
      --out "$REMOTE"; then
      ok=1
      break
    fi
    echo "preflight failed (attempt ${attempt}); waiting for the rollout to settle" >&2
    sleep 5
  done
  if [ "$ok" -ne 1 ]; then
    echo "budget ${B} ms never became the live value on every replica" >&2
    exit 3
  fi

  rm -rf "$ROOT/budget_${B}"
  mkdir -p "$ROOT/budget_${B}"
  kubectl -n "$NS" cp "$POD:$REMOTE/." "$ROOT/budget_${B}/" >/dev/null
  after_run=$(expect_budget "$B")
  printf '%s\n' \
    "$before" > "$ROOT/budget_${B}/budget_before_ms.txt"
  printf '%s\n' \
    "$after" > "$ROOT/budget_${B}/budget_after_rollout_ms.txt"
  printf '%s\n' \
    "$after_run" > "$ROOT/budget_${B}/budget_after_run_ms.txt"
  assert_artifact "$ROOT/budget_${B}" "$B"
  echo "==> $ROOT/budget_${B} (live sample before=${before}, after=${after_run} ms)"
done

echo "artifacts under $ROOT/budget_* (run id ${RUN_ID})"
