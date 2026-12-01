# Large-scale test on EKS

Generated 2026-12-01T18:31:25+00:00 on `llm-gw-test / ap-south-1` (2x t4g.small service nodes (gateway + embedding) + 1x t4g.small auxiliary node (generator, mock, Redis)). Gateway `http://gateway-lb.llm-gateway.svc`.

Corpus: 40 groups x 4 phrasings = 160 prompts. **25 concurrent**, 48 max output tokens, mock upstream, 1 repetitions with shuffled arm order.

Two different clocks are reported and never mixed:

- **TTFT** = time to first content token (what a user waits before text starts).
- **mean e2e** = mean of per-request total latency (not wall/requests).

Each cell is `median [min, max]` across repetitions.

## Arm 1 - cache off vs on (160 requests per pass)

| arm | ok | hit rate | hit precision | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | req/s | upstream | wrong | retries |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache off | 1 runs | 0.000 [0.000, 0.000] | — | 136.8 [136.8, 136.8] | 193.2 [193.2, 193.2] | 844.1 [844.1, 844.1] | 5.9 [5.9, 5.9] | 27.2 [27.2, 27.2] | 160 [160, 160] | 0 [0, 0] | 0 [0, 0] |
| cold cache | 1 runs | 0.125 [0.125, 0.125] | 0.950 [0.950, 0.950] | 629.7 [629.7, 629.7] | 679.0 [679.0, 679.0] | 1173.8 [1173.8, 1173.8] | 8.1 [8.1, 8.1] | 19.7 [19.7, 19.7] | 140 [140, 140] | 1 [1, 1] | 0 [0, 0] |
| 40 canonicals pre-warmed | 1 runs | 0.375 [0.375, 0.375] | 1.0 [1.0, 1.0] | 617.0 [617.0, 617.0] | 685.4 [685.4, 685.4] | 872.4 [872.4, 872.4] | 6.1 [6.1, 6.1] | 26.4 [26.4, 26.4] | 100 [100, 100] | 0 [0, 0] | 0 [0, 0] |
| repeat traffic (hot cache) | 1 runs | 1.0 [1.0, 1.0] | 1.0 [1.0, 1.0] | 45.8 [45.8, 45.8] | 217.7 [217.7, 217.7] | 142.0 [142.0, 142.0] | 0.948 [0.948, 0.948] | 168.8 [168.8, 168.8] | 0 [0, 0] | 0 [0, 0] | 0 [0, 0] |

Arm order per repetition: [['repeat', 'cold', 'cache_off', 'warm']]

**Reading the warm row:** 40 canonicals are pre-warmed, then all 160 prompts are sent, so the overall hit rate includes prompts the cache has already seen. First-sight and repeat paraphrase rates are in Arm 2, not in this table.

## Method and caveats

- Topology: 2x t4g.small service nodes (gateway + embedding) + 1x t4g.small auxiliary node (generator, mock, Redis). Gateway 2 replicas, embedding 2 replicas, cache and coordination on separate Redis instances. HPAs pinned to a fixed size for the run.
- Semantic lookup budget: **500.0 ms**; gateway micro-batch 16 texts / 8.0 ms.
- The load generator, mock upstream, and both Redis instances run on a dedicated auxiliary node; the service nodes run only gateway and embedding. CPU peaks were not sampled during this run; see `bench/results/eks/cpu_probe.json` for a separate 1-rep probe.
- 25 connections opened before each arm; counters reset afterwards, so TCP setup is not counted as TTFT.
- Connect failures are retried up to 2 times and counted in the retry column. Zero retries in this run.
- `hit precision` = correct hits / attributed hits. Wrong hits are counted as errors, not successes. `hit rate` counts them as hits.
- Cost is modelled at an assumed $0.15 / $0.60 per million tokens against a free mock. It is an equivalent, not a bill.
- Absolute latency is a lab number because the upstream is a mock with fixed TTFT. Ratios between arms are the result.

Reproduce: `python bench/eks_load.py --phase all ...`

