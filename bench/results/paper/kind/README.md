# kind: 3 nodes, gateway at 1, 2 and 4 replicas

| replicas | steady availability (pod killed at t=20 s) | hit rate, 400 requests over 40 prompts (ceiling 90%) | single-flight efficiency, 20 bursts of 16 |
|---|---|---|---|
| 1 | not run | 5.5% (3.7-8.2) | 0.0 (16 upstream calls per burst) |
| 2 | 100% of 373 (98.98-100) | 23.3% (19.4-27.6) | 0.0 |
| 4 | 100% of 376 (98.99-100) | 58.5% (53.6-63.2) | 0.11 (0.06-0.18) |

Killing a replica under load cost no request at 2 and 4 replicas.

**Explained (see `../kind_budget5s/`).** The kind embedder is CPU-starved
(1 core per pod under Docker on the Mac), so embedding took 0.5-1.3 s under
this load. A debug rerun at 1 replica with gateway metrics showed 657 of ~720
lookups over the 500 ms `GATEWAY_CACHE_LOOKUP_BUDGET_MS` budget. A
budget-skipped lookup is a miss that by design does not join single-flight, and
its background store also needs an embedding; 208 of those were dropped, so
even exact repeats were never cached. With the budget at 5 s the same cluster
reaches a 93% hit rate and 0.99 coalescing efficiency at 2 and 4 replicas.
These numbers are therefore the embedder-overload regime, not the cache.
