#!/usr/bin/env bash
# 90-second walkthrough. Assumes `make stack` is up (gateway on 8080).
set -euo pipefail

BASE="${BASE:-http://127.0.0.1:8080}"
KEY="${KEY:-sk-dev-acme}"
ADMIN="${ADMIN:-dev-admin-token}"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }

say "1. Ready?"
curl -s "$BASE/readyz" | python3 -m json.tool

say "2. Miss (cold canonical)"
curl -s -o /dev/null -D - "$BASE/v1/chat/completions" \
  -H "authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"model":"local","stream":true,"temperature":0,"max_tokens":24,
       "messages":[{"role":"user","content":"What does a token bucket rate limiter do?"}]}' \
  | grep -iE 'HTTP/|x-gateway-cache'

say "3. Exact repeat (no embedding, no upstream)"
curl -s -o /dev/null -D - "$BASE/v1/chat/completions" \
  -H "authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"model":"local","stream":true,"temperature":0,"max_tokens":24,
       "messages":[{"role":"user","content":"What does a token bucket rate limiter do?"}]}' \
  | grep -iE 'HTTP/|x-gateway-cache'

say "4. Paraphrase (semantic hit or miss — both are honest)"
curl -s -o /dev/null -D - "$BASE/v1/chat/completions" \
  -H "authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"model":"local","stream":true,"temperature":0,"max_tokens":24,
       "messages":[{"role":"user","content":"Explain the token bucket algorithm for rate limiting."}]}' \
  | grep -iE 'HTTP/|x-gateway-cache'

say "5. Hard negative: leaky bucket (may hit, may miss — the report says which)"
curl -s -o /dev/null -D - "$BASE/v1/chat/completions" \
  -H "authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"model":"local","stream":true,"temperature":0,"max_tokens":24,
       "messages":[{"role":"user","content":"How does a leaky bucket rate limiter smooth traffic?"}]}' \
  | grep -iE 'HTTP/|x-gateway-cache'

say "6. Bypass header is a true no-cache control"
curl -s -o /dev/null -D - "$BASE/v1/chat/completions" \
  -H "authorization: Bearer $KEY" -H 'content-type: application/json' \
  -H 'x-gateway-cache-bypass: 1' \
  -d '{"model":"local","stream":true,"temperature":0,"max_tokens":8,
       "messages":[{"role":"user","content":"What does a token bucket rate limiter do?"}]}' \
  | grep -iE 'HTTP/|x-gateway-cache'

say "7. Temperature > 0.3 is not cacheable"
curl -s -o /dev/null -D - "$BASE/v1/chat/completions" \
  -H "authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"model":"local","stream":true,"temperature":0.9,"max_tokens":8,
       "messages":[{"role":"user","content":"What does a token bucket rate limiter do?"}]}' \
  | grep -iE 'HTTP/|x-gateway-cache'

say "8. Mid-stream failure contract (chaos: truncate after 3 tokens)"
# Only meaningful against the mock; real Ollama will just succeed.
curl -s -X POST http://127.0.0.1:9101/admin/config \
  -H 'content-type: application/json' \
  -d '{"truncate_after_tokens":3}' >/dev/null || true
curl -s -N "$BASE/v1/chat/completions" \
  -H "authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"model":"local","stream":true,"temperature":0,"max_tokens":48,
       "messages":[{"role":"user","content":"Explain circuit breaker state transitions."}]}' \
  | tail -8
# restore
curl -s -X POST http://127.0.0.1:9101/admin/config \
  -H 'content-type: application/json' \
  -d '{"truncate_after_tokens":null}' >/dev/null || true

say "9. Prometheus"
curl -s "$BASE/metrics" | grep -E 'gateway_ttft_seconds_count|gateway_cache_events_total' | head

say "10. Admin stats"
curl -s "$BASE/admin/stats" -H "x-admin-token: $ADMIN" \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({"cache":d["cache"],"ttft_ms":d["ttft_ms"],"singleflight":d["singleflight"]}, indent=2))'

say "Done. Full experiment: make bench → bench/results/experiment.md"
