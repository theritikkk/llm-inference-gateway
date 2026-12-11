# kind: 3 nodes, gateway at 1, 2 and 4 replicas

| replicas | steady availability (pod killed at t=20 s) | hit rate, 400 requests over 40 prompts (ceiling 90%) | single-flight efficiency, 20 bursts of 16 |
|---|---|---|---|
| 1 | not run | 5.5% (3.7-8.2) | 0.0 (16 upstream calls per burst) |
| 2 | 100% of 373 (98.98-100) | 23.3% (19.4-27.6) | 0.0 |
| 4 | 100% of 376 (98.99-100) | 58.5% (53.6-63.2) | 0.11 (0.06-0.18) |

Killing a replica under load cost no request at 2 and 4 replicas.

**Open anomaly, not yet explained.** The hit rate is far below the 90% ceiling and
rises with replica count, and concurrent identical requests are not coalesced
at all with 1 or 2 replicas. Locally the same gateway coalesces and caches these
workloads, so the cause is in the cluster set-up. The leading hypothesis is that
concurrent cache lookups exceed `GATEWAY_CACHE_LOOKUP_BUDGET_MS=500` (the remote
embedder is shared), which turns them into plain misses that also skip
single-flight; fewer requests per pod would explain why more replicas help.
This needs a rerun with gateway logs kept before these numbers are used.
