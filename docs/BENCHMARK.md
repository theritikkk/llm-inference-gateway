# Benchmark method

Numbers live in [`RESULTS.md`](RESULTS.md). This file is only about how they are
produced, so the two cannot drift.

## Definitions

| metric | definition |
|---|---|
| **TTFT** | client clock, from before the POST to the first `delta.content`. Includes gateway lookup, embedding, queueing and upstream time. |
| **mean e2e** | mean of per-request total latency, completion included. Not wall/requests (that is 1/throughput). |
| **hit rate** | `cache=hit` / successful requests. **Wrong hits count as hits.** |
| **hit precision** | correct hits / attributed hits. A hit is correct when the mock's response prefix maps back to the requesting topic group. |
| **wrong hits** | hits whose response came from a different topic group. Counted as errors. |
| **upstream calls** | read from the mock's own counter, not the gateway's self-report. |
| **budget exceeded** | lookups abandoned because the embedder exceeded `GATEWAY_CACHE_LOOKUP_BUDGET_MS`. |

TTFT and mean e2e are never mixed in a table.

## Corpus

`bench/corpus.py`: 40 topic groups × (1 canonical + 3 paraphrases) = 160 prompts,
with deliberate hard negatives (token vs leaky bucket, p95 vs p99, 429 vs 503,
enable vs disable persistence, semantic vs exact cache, SSE vs WebSocket, …).

`bench/holdout.py`: 15 additional groups written separately, never used to pick
the threshold or the guard rules. It is small (45 paraphrases) and exists to
test whether the guards generalise.

## Arms

| arm | what it measures |
|---|---|
| `cache_off` | `x-gateway-cache-bypass: 1`. No lookup, no store. True control. |
| `cold` | empty cache. Every request is new. |
| `warm` | 40 canonicals pre-warmed (uncounted), then all 160 sent. The hit rate includes seen prompts. |
| `repeat` | all 160 pre-warmed (uncounted), then the same 160 sent. Exact/alias hits only. |
| `share` | 800 requests with a controlled fraction drawn from pre-warmed canonicals; the rest are unseen paraphrases. |
| `latency` | the share workload at upstream TTFT 200 / 800 / 2000 ms. |
| `budget` | the share workload at lookup budgets 250 / 500 / 1000 ms. |

Arm order is shuffled per repetition (`--reps 3`) so CPU-credit or thermal drift
cannot systematically favour one arm. Every cell is `median [min, max]`.

## Harness rules

- The load client is aiohttp + uvloop. httpx added 150–300 ms of apparent TTFT
  at 50 concurrent streams on the same machine; the shipped client matches a
  50-process `curl` control within ~10–20 ms.
- One keep-alive session per run. `--prewarm N` opens N connections before each
  arm, then counters are reset, so TCP setup is not counted as TTFT.
- Requests that never reached the server (`status == 0`) are retried up to
  `--retry-connect` times and counted. Retries cannot hide a gateway failure
  because a request the server saw is never retried.
- On EKS the load generator runs **in-cluster**, so ISP and NAT effects are out
  of the measurement. The generator, mock upstream, and both Redis instances run
  on a dedicated auxiliary node; the service nodes run only gateway and
  embedding. Per-pod peak CPU is still reported with the results.
- Cached hits consume no upstream tokens, so their hosted cost is $0. The dollar
  column is an equivalent at an assumed price, not a bill.

## Correctness evaluation

`bench/evaluate_cache.py` is separate from the latency benchmark. It reports:

- paraphrase-only precision and recall, with and without guards
- AUROC of the embedding score against the best wrong neighbour
- the same on the tuning corpus and on the holdout

Canonical self-matches are excluded because they are trivially correct and
inflate precision by construction.

## Reproduce

```bash
make stack && make bench      # laptop, 3 reps
make calibrate                # precision/recall, tuning + holdout

# EKS
python bench/eks_load.py --phase all \
  --base-url http://gateway-lb.llm-gateway.svc \
  --mock-admin http://mock-admin.llm-gateway.svc:9101 --reps 3
python bench/eks_report.py    # report built from artifacts only
bash scripts/budget_sweep.sh
```
