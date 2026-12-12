# kind with a 5 s cache-lookup budget

The same run as `../kind/`, with `GATEWAY_CACHE_LOOKUP_BUDGET_MS=5000` so the
CPU-starved kind embedder does not turn lookups into misses. Per-pod gateway
metrics (`metrics.txt`) and logs (`gateway.log.txt.gz`) are kept for each stage.

| replicas | hit rate, 400 requests over 40 prompts (ceiling 90%) | single-flight efficiency, 20 bursts of 16 | bursts served by one model call | availability with a pod killed at t=20 s |
|---|---|---|---|---|
| 1 | 93.0% (90.1-95.1) | 0.65 (0.45-0.85) | 13 of 20 | not run |
| 2 | 93.3% (90.4-95.3) | 0.99 (0.98-1.00) | 17 of 20 | 100% of 431 |
| 4 | 93.3% (90.4-95.3) | 0.99 (0.98-1.00) | 18 of 20 | 100% of 423 |

No lookup exceeded the budget and no embedding was dropped. The hit rate is
above the 90% exact-repeat ceiling because some first-time prompts hit
semantically. Single-flight coalesces across replicas through Redis.
