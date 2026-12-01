# Large-scale test on EKS

Generated 2026-12-01T18:28:17+00:00 on `llm-gw-test / ap-south-1` (2x t4g.small service nodes (gateway + embedding) + 1x t4g.small auxiliary node (generator, mock, Redis)). Gateway `http://gateway-lb.llm-gateway.svc`.

Corpus: 40 groups x 4 phrasings = 160 prompts. **25 concurrent**, 48 max output tokens, mock upstream, 3 repetitions with shuffled arm order.

Two different clocks are reported and never mixed:

- **TTFT** = time to first content token (what a user waits before text starts).
- **mean e2e** = mean of per-request total latency (not wall/requests).

Each cell is `median [min, max]` across repetitions.

## Arm 2 - repeat-share sweep

`share` = fraction of requests drawn from the 40 pre-warmed canonicals; the rest are paraphrases that the cache was not seeded with.

Three arms run in a fixed order behind a generation-fenced flush: **bypass**, **exact** (exact + alias lookups only, semantic disabled), and **semantic** (normal). The tables sort bypass, exact, semantic so the exact arm is the control for what semantic matching adds.

`first-sight` = first occurrence of a normalised prompt in the arm, excluding the pre-warm set. `repeat` = a later occurrence. Each request belongs to exactly one of three classes: pre-warmed exact, first-sight paraphrase, or repeat paraphrase.

| repeat share | arm | hit | first-sight para | repeat para | para precision | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | req/s | upstream |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 20% | semantic | 67.9% | 7.5% | 71.9% | 96.6% | 44.5 | 441.5 | 394.7 | 13.38 | 59.8 | 257 |

## Method and caveats

- Topology: 2x t4g.small service nodes (gateway + embedding) + 1x t4g.small auxiliary node (generator, mock, Redis). Gateway 2 replicas, embedding 2 replicas, cache and coordination on separate Redis instances. HPAs pinned to a fixed size for the run.
- Semantic lookup budget: **250.0 ms**; gateway micro-batch 16 texts / 8.0 ms.
- The load generator, mock upstream, and both Redis instances run on a dedicated auxiliary node; the service nodes run only gateway and embedding. CPU peaks were not sampled during this run; see `bench/results/eks/cpu_probe.json` for a separate 1-rep probe.
- 25 connections opened before each arm; counters reset afterwards, so TCP setup is not counted as TTFT.
- Connect failures are retried up to 2 times and counted in the retry column. Zero retries in this run.
- `hit precision` = correct hits / attributed hits. Wrong hits are counted as errors, not successes. `hit rate` counts them as hits.
- Cost is modelled at an assumed $0.15 / $0.60 per million tokens against a free mock. It is an equivalent, not a bill.
- Absolute latency is a lab number because the upstream is a mock with fixed TTFT. Ratios between arms are the result.

Reproduce: `python bench/eks_load.py --phase all ...`

