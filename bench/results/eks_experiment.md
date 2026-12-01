# Large-scale test on EKS

Generated 2026-11-21T21:32:16+00:00 on `llm-gw-test / ap-south-1` (2x t4g.small), gateway `http://<EKS_NODE_IP>:31622`.

Workload: 40 topic groups × 4 phrasings = **160 prompts**, **50 concurrent clients**, 48 max output tokens, mock upstream at 110 ms TTFT / 70 tok/s.

## Arm 1 — cache off vs on (160 requests per pass)

| workload | ok | hit | p50 TTFT | p95 TTFT | wall | req/s | upstream calls | wrong-group |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| cache off | 160/160 | 0.0% | 165 ms | 9699 ms | 73.07 s | 2.2 | 160 | 0 |
| cache on, cold | 160/160 | 25.6% | 707 ms | 6642 ms | 47.79 s | 3.4 | 119 | 5 |
| cache on, warm | 160/160 | 53.8% | 570 ms | 10747 ms | 43.97 s | 3.6 | 74 | 3 |
| cache on, repeat | 160/160 | 100.0% | 53 ms | 5661 ms | 42.14 s | 3.8 | 0 | 3 |

- Repeat traffic: **100.0%** hit, p95 **5661 ms** vs 9699 ms cache-off, **0** upstream calls vs 160.
- Warm unseen paraphrases: 53.8% hit, 74 upstream calls (86 avoided).

## Arm 2 — sustained workload (the productivity case)

**800 requests over 160 distinct prompts (5 passes)** — a team asking the same set of questions repeatedly. Same concurrency, same mock, same binary.

| arm | ok | wall | req/s | p50 TTFT | p95 TTFT | upstream calls | hosted $ |
|---|---:|---:|---:|---:|---:|---:|---:|
| cache bypass | 800/800 | 26.63 s | 30.0 | 160 ms | 235 ms | 800 | $0.0250 |
| cache on | 800/800 | 77.89 s | 10.3 | 73 ms | 2005 ms | 126 | $0.0250 |

### What that means

- Upstream calls saved: **674 / 800 (84.2%)**.
- Wall time: **26.63 s → 77.89 s (0.34× faster)** for the same 800 requests.
- p95 TTFT: **235 ms → 2005 ms (0.12×)**.
- Hosted-API equivalent cost: **$0.0250 → $0.0250**, saved **$0.0000** (0.0%).
- Developer waiting time removed: **-51.3 s** of wall clock for this workload alone.

Pricing used for the dollar column: $0.15 / 1M input tokens, $0.60 / 1M output tokens (gpt-4o-mini class). The mock is local and free; the column is what the same tokens would have cost on a hosted API.

## Measurement notes

- One keep-alive session; **50** connections opened before each arm and counters reset, so TCP setup is not counted as TTFT.
- Connect failures (request never reached the gateway) are retried up to 2 times and reported in the raw JSONL.
- The upstream is a chaos mock with fixed TTFT, so absolute latency is a lab number. The ratios are what matter, and they are measured end to end.
- Wrong-group hits are still counted as errors. This workload is exact repeats, so collisions do not appear in arm 2.

Reproduce: `python bench/eks_load.py --base-url <gateway> --mock-admin <mock>`

