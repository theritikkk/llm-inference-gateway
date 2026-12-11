# Fault injection after the breaker fix

The same 13 scenarios as `../faults_before_breaker_fix/`, run after
`CircuitBreaker.on_health_ok()` was added (a passing health check now moves an
open breaker to half-open at once instead of waiting out the cooldown).

| scenario | C4 violations before | after | recover-window availability before | after |
|---|---:|---:|---:|---:|
| all_backends_down | 1694 | 193 | 48.2% | 66.4% |
| the other 12 | 0 | 0 | 100% | 100% |

All 193 remaining 503s fall in the first ~3.1 s after the backends come back,
which is the health-check detection lag; from then on every request is
served (200). Before the fix 503s continued until the breaker's maximum
cooldown. The recover-window availability is a request count, and fast
503s are over-represented in it, so the 3.1 s figure is the better measure.

`recovery_s` here excludes cache hits served from the pool (see
`bench/paper/faults.py:recovery_time`), so it is not comparable with the
before run, which counted them.

Files: `requests.jsonl.gz` (every request), `summary.json`, `meta.json`.
Gateway and toxiproxy logs are kept locally only.
