#!/usr/bin/env bash
# End-to-end smoke test against a running stack (gateway + Redis + upstream).
# Asserts the contract the README promises instead of printing it:
#   miss -> exact hit -> bypass -> uncacheable temperature -> auth -> metrics.
#
#   BASE=http://127.0.0.1:8080 bash scripts/smoke.sh
set -euo pipefail

BASE="${BASE:-http://127.0.0.1:8080}"
KEY="${KEY:-sk-dev-acme}"
PROMPT="smoke $(date +%s%N): what does a token bucket rate limiter do?"

fail() { echo "FAIL: $*" >&2; exit 1; }

# chat <extra curl args...> -> prints the x-gateway-cache header value
chat() {
  local body=$1; shift
  curl -sS -o /tmp/smoke.body -D /tmp/smoke.headers "$BASE/v1/chat/completions" \
    -H "authorization: Bearer $KEY" -H 'content-type: application/json' "$@" -d "$body"
  tr -d '\r' </tmp/smoke.headers | awk -F': ' 'tolower($1)=="x-gateway-cache"{print $2}'
}
status() { tr -d '\r' </tmp/smoke.headers | awk 'NR==1{print $2}'; }

body() {
  printf '{"model":"local","stream":true,"temperature":%s,"max_tokens":16,"messages":[{"role":"user","content":"%s"}]}' "$1" "$2"
}

ready=$(curl -sS "$BASE/readyz")
echo "readyz: $ready"
grep -q '"status":"ready"' <<<"$ready" || fail "gateway not ready"

c=$(chat "$(body 0 "$PROMPT")"); [ "$(status)" = 200 ] || fail "first request status $(status)"
[ "$c" = miss ] || fail "first request should miss, got '$c'"
grep -q 'data: \[DONE\]' /tmp/smoke.body || fail "stream did not end with [DONE]"

hit=""
for _ in 1 2 3 4 5; do  # the store is written after the stream finishes
  hit=$(chat "$(body 0 "$PROMPT")")
  [ "$hit" = hit ] && break
  sleep 0.5
done
[ "$hit" = hit ] || fail "repeat should hit, got '$hit'"

c=$(chat "$(body 0 "$PROMPT")" -H 'x-gateway-cache-bypass: 1')
[ "$c" = bypass ] || fail "bypass header should bypass, got '$c'"

c=$(chat "$(body 0.9 "$PROMPT")")
[ "$c" = bypass ] || fail "temperature 0.9 must not be served from cache, got '$c'"

code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/v1/chat/completions" \
  -H 'content-type: application/json' -d "$(body 0 "$PROMPT")")
[ "$code" = 401 ] || fail "missing API key should be 401, got $code"

# Not `curl | grep -q`: grep exits at the first match, curl then dies of SIGPIPE
# and pipefail turns a pass into a failure.
metrics=$(curl -sS "$BASE/metrics")
grep -q '^gateway_' <<<"$metrics" || fail "no gateway_ metrics exported"

echo "smoke: OK"
