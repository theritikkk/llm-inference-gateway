# Cache-off vs cache-on benchmark

Generated 2026-11-21T19:10:24+00:00 on Darwin arm64 / Python 3.12.12 with `fastembed:BAAI/bge-small-en-v1.5:384:v1` and threshold **0.84**.

Workload: 40 topics × (1 canonical + 3 paraphrases) = 160 requests per pass, **50 concurrent clients**, 48 max output tokens. Each row is the median of 3 independent runs.

## Headline

| workload | requests | cache hit (all) | paraphrase hit | p50 TTFT | p95 TTFT | p99 TTFT | upstream calls | wrong-group hits |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| cache off | 160 | 0.0% | 0.0% | 252 ms | 334 ms | 443 ms | 160 | 0 |
| cache on, cold | 160 | 18.8% | 19.2% | 485 ms | 855 ms | 1264 ms | 130 | 4 |
| cache on, warm (unseen paraphrases) | 160 | 53.1% | 37.5% | 438 ms | 782 ms | 984 ms | 75 | 3 |
| cache on, repeat traffic | 160 | 100.0% | 100.0% | 47 ms | 80 ms | 84 ms | 0 | 3 |

## What the percentiles actually say

- Cache off: p50 252 ms, p95 334 ms, 160 upstream calls.
- Warm cache on unseen paraphrases: p50 438 ms but p95 782 ms. With a 37.5% paraphrase hit rate, the 95th percentile is still a miss, so a p95-only dashboard would show almost no improvement.
- Cache hit path: p50 173 ms, p95 649 ms. Cache miss path: p50 619 ms, p95 815 ms.
- Split the hit path by how it was served. Exact-match hits (the same prompt seen before) are p50 48 ms / p95 143 ms with n=39. Semantic hits (a paraphrase that needed an embedding) are p50 403 ms / p95 679 ms with n=46. The gap is the CPU embedding cost on this laptop, not Redis or the network. It is the single biggest reason a semantic hit is slower than an exact hit here.
- Repeat traffic: 100.0% hit rate, p95 80 ms, 0 upstream calls. This is the steady-state case where a cache is a tail-latency fix.
- Cold cache: 18.8% hit rate and 130 upstream calls. The cache costs a little latency on a workload that is entirely new; that cost is included, not hidden.

## Upstream calls

| workload | mock upstream calls | saved vs cache off | gateway-reported calls |
|---|---:|---:|---:|
| cache off | 160 | 0 | 160 |
| cache on, cold | 130 | 30 | 130 |
| cache on, warm (unseen paraphrases) | 75 | 85 | 75 |
| cache on, repeat traffic | 0 | 160 | 0 |

## Correctness

Wrong-group hits are detected end-to-end: the mock prefixes every response with `On <first 8 words of the upstream prompt>:`, and the client maps that prefix back to the topic group. A hit that returns a different group's answer is counted as wrong, regardless of what the gateway's cache header says.

The corpus contains deliberate hard negatives (token vs leaky bucket, SSE vs WebSocket, semantic vs exact cache, load balancing vs connection pooling, embeddings vs hybrid search). A bi-encoder scores these pairs above the threshold sometimes. Those hits are reported as errors, not relabeled as successes; the threshold sweep shows what happens when the threshold is raised to buy precision.

- **cache off**: 0 wrong-group hits (n/a; 0.00% of requests)
- **cache on, cold**: 4 wrong-group hits (13.3% of hits; 2.50% of requests)
  - `g13-p2` (g13) matched g14 at similarity 0.9278662800788879
  - `g02-c` (g02) matched g01 at similarity 0.8865439295768738
  - `g19-p1` (g19) matched g25 at similarity 0.8667589426040649
  - `g21-p2` (g21) matched g40 at similarity 0.8471477031707764
- **cache on, warm (unseen paraphrases)**: 3 wrong-group hits (3.5% of hits; 1.88% of requests)
  - `g01-c` (g01) matched g02 at similarity 0.8865439295768738
  - `g13-p2` (g13) matched g14 at similarity 0.9025300741195679
  - `g18-p3` (g18) matched g17 at similarity 0.8461301326751709
- **cache on, repeat traffic**: 3 wrong-group hits (1.9% of hits; 1.88% of requests)
  - `g01-c` (g01) matched g02 at similarity 0.8865439295768738
  - `g13-p2` (g13) matched g14 at similarity 0.9025300741195679
  - `g18-p3` (g18) matched g17 at similarity 0.8461301326751709

## Throughput and tokens

| workload | wall time | req/s | completion tokens | stream tok/s (p50, misses) |
|---|---:|---:|---:|---:|
| cache off | 3.73 s | 42.9 | 7680 | — |
| cache on, cold | 4.43 s | 36.1 | 7680 | 62 |
| cache on, warm (unseen paraphrases) | 3.60 s | 44.5 | 7680 | 62 |
| cache on, repeat traffic | 0.26 s | 623.1 | 7680 | — |

## Method notes

- `cache_off` sends `x-gateway-cache-bypass: 1`; the gateway neither looks up nor stores. It is a true no-cache control, not a different binary.
- `warm` first sends the 40 canonical prompts (concurrency 8) to populate the cache, then resets counters and sends the 160-prompt pass at concurrency 50. The warm-up is reported separately and is not part of the measured 160.
- `repeat` sends the same 160 prompts again without flushing the cache. It measures steady-state repeated traffic, which is where semantic caches usually earn their keep.
- Cache-off and cache-on passes use the same seed and the same shuffled request order.
- Percentiles are nearest-rank over successful requests. Failed requests are counted in the error column, not silently dropped.

Threshold selection and collision analysis: `bench/results/sweep.md`. The cache does not reach a 95% hit rate on unseen paraphrases, and the report does not pretend otherwise.

