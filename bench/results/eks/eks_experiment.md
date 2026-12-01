# Large-scale test on EKS

Generated 2026-12-01T18:18:15+00:00 on `llm-gw-test / ap-south-1` · run `final4-20261130T143555Z`.
Placement read from the cluster: bench on ip-192-168-3-208.ap-south-1.compute.internal; embedding on ip-192-168-12-184.ap-south-1.compute.internal, ip-192-168-39-153.ap-south-1.compute.internal; gateway on ip-192-168-12-184.ap-south-1.compute.internal, ip-192-168-39-153.ap-south-1.compute.internal; mock-local on ip-192-168-3-208.ap-south-1.compute.internal; redis on ip-192-168-3-208.ap-south-1.compute.internal; redis-cache on ip-192-168-3-208.ap-south-1.compute.internal.
Gateway 2 replicas, embedding 2 replicas, separate Redis for cache and for coordination. HPAs pinned for the run.

Corpus: 40 groups x 4 phrasings = 160 prompts. **25 concurrent**, 48 max output tokens, mock upstream. The repeat-share arms are one pass per arm at each share, run in a fixed order behind a generation-fenced flush: bypass, semantic, then exact. The semantic measurement therefore never starts behind exact-mode background writes. The tables sort bypass, exact, semantic.

Two clocks, never mixed:

- **TTFT** — time to first content token.
- **mean e2e** — mean of per-request total latency (completion included). It is not wall/requests; that is 1/throughput.

Arm 1 cells are `median [min, max]` across 3 repetitions; the share, latency, and budget tables are one pass per point.

### Configuration under test

- semantic lookup budget **500.0 ms**
- gateway embedding micro-batch **16** texts / **8.0 ms**
- peak CPU in a **separate 1-rep probe** of the same suite at 25 concurrent (16 samples, every 2 s): bench 141 m, gateway 252 m (limit 500 m), embedding 387 m (limit 1000 m). Artifact: `bench/results/eks/cpu_probe.json`.

The 3-rep run itself was not instrumented for CPU. Neither replica is CPU-saturated (gateway 50%, embedding 39% of its limit), so the budget skips come from inference serialisation and burst arrival, not from a CPU ceiling.

## Arm 1 — cache off vs on (160 requests per pass)

| arm | hit rate | hit precision | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | req/s | upstream | wrong hits | retries | budget skips |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache off | 0.0% [0.0%, 0.0%] | — | 136.5 [134.8, 140.6] | 207.6 [204.1, 211.7] | 851.1 [849.4, 863.8] | 5.90 [5.87, 5.98] | 27.1 [26.8, 27.2] | 160 [160, 160] | 0 [0, 0] | 0 [0, 0] | 0 [0, 0] |
| cold cache | 16.2% [9.4%, 20.0%] | 88.5% [87.5%, 93.3%] | 489.1 [455.2, 612.8] | 681.5 [676.7, 687.3] | 1049.8 [1024.8, 1197.4] | 7.40 [7.16, 8.23] | 21.6 [19.4, 22.4] | 134 [128, 145] | 3 [1, 4] | 0 [0, 0] | 42 [32, 86] |
| 40 canonicals pre-warmed | 43.1% [35.0%, 46.2%] | 97.3% [96.4%, 98.6%] | 485.4 [369.7, 562.8] | 697.2 [675.5, 702.6] | 814.8 [747.0, 904.8] | 5.71 [5.49, 6.27] | 28.0 [25.5, 29.1] | 91 [86, 104] | 2 [1, 2] | 0 [0, 0] | 55 [40, 74] |
| repeat traffic (hot cache) | 100.0% [100.0%, 100.0%] | 100.0% [100.0%, 100.0%] | 41.2 [39.5, 73.7] | 90.1 [88.7, 109.9] | 94.9 [87.0, 102.8] | 0.67 [0.58, 0.72] | 240.5 [222.3, 275.7] | 0 [0, 0] | 0 [0, 0] | 0 [0, 0] | 0 [0, 0] |

Arm order per repetition: `[['repeat', 'cold', 'cache_off', 'warm'], ['cache_off', 'warm', 'repeat', 'cold'], ['cache_off', 'cold', 'warm', 'repeat']]`

**Reading the warm row:** 40 canonicals are pre-warmed and then all 160 prompts are sent. The hit rate therefore includes prompts the cache has already seen. It is *not* a paraphrase-recall number. Paraphrase-only recall and precision are in `bench/results/calibration.md`.

**The cold and warm rows are budget-bound.** 120 distinct paraphrases arrive with no repeat traffic to pace them, so the 500 ms lookup budget skips a large share of the first-sight embeddings (see the budget-skips column). Their hit rates are end-to-end numbers, not pure semantic recall; the share sweep, which has repeats, is the cleaner semantic measurement.

**Repeat traffic** is 100% hit by construction (all 160 were pre-warmed). It measures exact/alias hits, not semantic ones. Alias TTL is **900 s**: a prompt asked less often than that falls back to the semantic path once the alias expires.

## Arm 2 — repeat-share sweep (800 requests each)

`share` is the fraction of requests drawn from the 40 pre-warmed canonicals; the rest are paraphrases the cache was not seeded with. Three arms share one process and one configuration: **bypass** (`x-gateway-cache-bypass`), **exact** (exact + alias lookups, semantic disabled, `x-gateway-cache-mode: exact`), and **semantic** (normal). Requests are assigned to exactly one class by normalized prompt and start order: *pre-warmed exact*, *first-sight paraphrase* (first occurrence in the arm, excluding the pre-warm set), and *repeat paraphrase* (a later occurrence).

| repeat share | arm | hit | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | req/s | upstream | wrong pairs | hit precision |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 20% | bypass | 0.0% | 128.5 | 181.8 | 834.1 | 27.07 | 29.6 | 800 | 0 | — |
| 20% | exact | 73.0% | 58.0 | 209.8 | 299.1 | 10.03 | 79.7 | 216 | 0 | 100.0% |
| 20% | semantic | 82.8% | 53.6 | 673.0 | 329.9 | 10.59 | 75.5 | 138 | 3 | 98.3% |
| 50% | bypass | 0.0% | 129.3 | 176.8 | 831.7 | 26.96 | 29.7 | 800 | 0 | — |
| 50% | exact | 77.8% | 44.8 | 205.4 | 260.1 | 8.89 | 89.9 | 178 | 0 | 100.0% |
| 50% | semantic | 86.6% | 45.9 | 657.7 | 264.1 | 8.53 | 93.8 | 107 | 2 | 99.4% |
| 80% | bypass | 0.0% | 128.8 | 178.8 | 831.8 | 26.87 | 29.8 | 800 | 0 | — |
| 80% | exact | 83.2% | 41.1 | 211.1 | 213.5 | 7.42 | 107.8 | 134 | 0 | 100.0% |
| 80% | semantic | 88.8% | 35.4 | 617.5 | 214.2 | 7.56 | 105.8 | 90 | 2 | 99.6% |

Hit decomposition and lookup accounting:

| repeat share | arm | class | n | hit | precision | wrong pairs |
|---|---|---|---:|---:|---:|---:|
| 20% | bypass | prewarmed_exact | 160 | 0.0% | — | 0 |
| 20% | bypass | first_sight_paraphrase | 120 | 0.0% | — | 0 |
| 20% | bypass | repeat_paraphrase | 520 | 0.0% | — | 0 |
| 20% | exact | prewarmed_exact | 160 | 100.0% | 100.0% | 0 |
| 20% | exact | first_sight_paraphrase | 120 | 0.0% | — | 0 |
| 20% | exact | repeat_paraphrase | 520 | 81.5% | 100.0% | 0 |
| 20% | semantic | prewarmed_exact | 160 | 100.0% | 100.0% | 0 |
| 20% | semantic | first_sight_paraphrase | 120 | 18.3% | 95.5% | 1 |
| 20% | semantic | repeat_paraphrase | 520 | 92.3% | 97.9% | 3 |
| 50% | bypass | prewarmed_exact | 400 | 0.0% | — | 0 |
| 50% | bypass | first_sight_paraphrase | 120 | 0.0% | — | 0 |
| 50% | bypass | repeat_paraphrase | 280 | 0.0% | — | 0 |
| 50% | exact | prewarmed_exact | 400 | 100.0% | 100.0% | 0 |
| 50% | exact | first_sight_paraphrase | 120 | 0.0% | — | 0 |
| 50% | exact | repeat_paraphrase | 280 | 79.3% | 100.0% | 0 |
| 50% | semantic | prewarmed_exact | 400 | 100.0% | 100.0% | 0 |
| 50% | semantic | first_sight_paraphrase | 120 | 30.8% | 97.3% | 1 |
| 50% | semantic | repeat_paraphrase | 280 | 91.4% | 98.8% | 2 |
| 80% | bypass | prewarmed_exact | 640 | 0.0% | — | 0 |
| 80% | bypass | first_sight_paraphrase | 120 | 0.0% | — | 0 |
| 80% | bypass | repeat_paraphrase | 40 | 0.0% | — | 0 |
| 80% | exact | prewarmed_exact | 640 | 100.0% | 100.0% | 0 |
| 80% | exact | first_sight_paraphrase | 120 | 0.0% | — | 0 |
| 80% | exact | repeat_paraphrase | 40 | 65.0% | 100.0% | 0 |
| 80% | semantic | prewarmed_exact | 640 | 100.0% | 100.0% | 0 |
| 80% | semantic | first_sight_paraphrase | 120 | 30.0% | 94.4% | 2 |
| 80% | semantic | repeat_paraphrase | 40 | 85.0% | 97.1% | 1 |

The first-sight class is the semantic-value measurement. A budget skip is not a wrong answer, but it is also not a hit; both are shown so the end-to-end number cannot hide behind attempted recall.

| repeat share | arm | n | attempted | attempted hits | attempted recall | budget skips | semantic-disabled skips | end-to-end hit |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 20% | bypass | 120 | 0 | 0 | — | 0 | 0 | 0.0% |
| 20% | exact | 120 | 0 | 0 | — | 0 | 120 | 0.0% |
| 20% | semantic | 120 | 56 | 22 | 39.3% | 64 | 0 | 18.3% |
| 50% | bypass | 120 | 0 | 0 | — | 0 | 0 | 0.0% |
| 50% | exact | 120 | 0 | 0 | — | 0 | 120 | 0.0% |
| 50% | semantic | 120 | 85 | 37 | 43.5% | 35 | 0 | 30.8% |
| 80% | bypass | 120 | 0 | 0 | — | 0 | 0 | 0.0% |
| 80% | exact | 120 | 0 | 0 | — | 0 | 120 | 0.0% |
| 80% | semantic | 120 | 92 | 36 | 39.1% | 28 | 0 | 30.0% |

| repeat share | arm | attempted success (all classes) | budget skips | semantic-disabled skips | exact/alias hits | semantic hits | reason coverage |
|---|---|---:|---:|---:|---:|---:|---:|
| 20% | bypass | — | 0 | 0 | 0 | 0 | 800/800 |
| 20% | exact | 100.0% | 0 | 216 | 584 | 0 | 800/800 |
| 20% | semantic | 92.3% | 83 | 0 | 605 | 57 | 800/800 |
| 50% | bypass | — | 0 | 0 | 0 | 0 | 800/800 |
| 50% | exact | 100.0% | 0 | 178 | 622 | 0 | 800/800 |
| 50% | semantic | 92.2% | 48 | 0 | 628 | 65 | 800/800 |
| 80% | bypass | — | 0 | 0 | 0 | 0 | 800/800 |
| 80% | exact | 100.0% | 0 | 134 | 666 | 0 | 800/800 |
| 80% | semantic | 92.6% | 33 | 0 | 668 | 42 | 800/800 |

An attempted lookup is one that actually ran the exact/alias or embedding path. Budget and exact-mode skips are excluded from `attempted success` and counted separately; the old hit rate silently folded them in. `reason coverage` is requests with a recorded `x-gateway-cache-reason`; a coalesced single-flight hit is recorded as `semantic`, because the leader's semantic lookup found the entry.

Flush and entry-count assertions, recorded per arm before measurement. `writer drained` is cluster-wide: it waits for every replica's background queue, not only the replica that served the flush:

| repeat share | arm | entries after flush | aliases after flush | writer drained | writers pending (cluster) | entries at start | aliases at start | stale writes |
|---|---|---:|---:|---|---:|---:|---:|---:|
| 20% | bypass | 0 | 0 | True | 0 | 0 | 0 | 0 |
| 20% | exact | 0 | 0 | True | 0 | 40 | 0 | 0 |
| 20% | semantic | 0 | 0 | True | 0 | 40 | 0 | 0 |
| 50% | bypass | 0 | 0 | True | 0 | 0 | 0 | 0 |
| 50% | exact | 0 | 0 | True | 0 | 40 | 0 | 0 |
| 50% | semantic | 0 | 0 | True | 0 | 40 | 0 | 0 |
| 80% | bypass | 0 | 0 | True | 0 | 0 | 0 | 0 |
| 80% | exact | 0 | 0 | True | 0 | 40 | 0 | 0 |
| 80% | semantic | 0 | 0 | True | 0 | 40 | 0 | 0 |

**Reading the first-sight column:** it is semantic recall only when the hit was a semantic hit; an exact hit on the pre-warmed canonical is not paraphrase recall. Every class is reported separately and every class's precision is over attributed hits, so a wrong cross-topic hit cannot hide in the overall hit rate. `wrong pairs` counts distinct (request group, answered group) pairs, not requests, so repeated wrong hits on one pair count once.

## Arm 3 — upstream latency curve (80% repeat share, 800 requests)

| upstream TTFT | arm | hit | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | req/s |
|---|---|---:|---:|---:|---:|---:|---:|
| 200 ms | bypass | 0.0% | 215.0 | 248.5 | 917.1 | 29.68 | 26.9 |
| 200 ms | semantic | 89.9% | 29.8 | 628.4 | 198.9 | 7.09 | 112.9 |
| 800 ms | bypass | 0.0% | 815.7 | 849.3 | 1520.0 | 48.92 | 16.4 |
| 800 ms | semantic | 90.6% | 20.6 | 1066.8 | 225.0 | 8.21 | 97.5 |
| 2000 ms | bypass | 0.0% | 2015.3 | 2044.4 | 2719.2 | 87.25 | 9.2 |
| 2000 ms | semantic | 90.8% | 11.6 | 2137.8 | 316.8 | 11.99 | 66.7 |

## Arm 4 — semantic-lookup time budget (20% repeat share)

The budget bounds only the embedding step; exact and alias lookups are never bounded. Above it, the request goes upstream and is stored in the background. Same 800 requests, same hardware; only the budget changes. Each point was run against a verified live budget and started from a generation-fenced flush, so a previous point cannot warm it.

| budget ms | hit | first-sight attempted | first-sight attempted recall | budget skips | first-sight para | repeat para | para precision | entries after flush | entries at start | entries at end | writers at start | writers at end | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | upstream |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | 67.9% | 20/120 | 45.0% | 232 | 7.5% | 71.9% | 97.6% | 0 | 40 | 151 | 0 | 74 | 44.5 | 441.5 | 394.7 | 13.38 | 257 |
| 500 | 86.9% | 89/120 | 38.2% | 40 | 28.3% | 96.3% | 98.4% | 0 | 40 | 129 | 0 | 0 | 57.8 | 647.5 | 268.7 | 8.97 | 105 |
| 1000 | 90.4% | 120/120 | 40.8% | 0 | 40.8% | 98.8% | 98.5% | 0 | 40 | 112 | 0 | 0 | 69.1 | 787.1 | 262.5 | 8.76 | 77 |

The shipped default is **500 ms**. Measured points: 250 ms, 500 ms, 1000 ms. Budget skips range from 0 to 232 per 800-request arm. First-sight attempted recall is 38.2%–45.0% across 20–120 attempted lookups per arm; the end-to-end first-sight column is lower where the budget skipped lookups. `writers at start` is zero at every point; `writers at end` is the cluster-wide background queue when the arm finished. A nonzero end backlog means responses were still waiting on vectors that the next repeat could have used. That is a cost of the budget, not a flush leak: the table shows every arm's flush left zero entries, zero aliases, and zero pending writers before the 40 canonicals were seeded in exact mode. The 250 ms point ended with 74 writers and a repeat-paraphrase hit of 71.9%; the 500 ms point ended with 0 and 96.3%. The sweep reports that pattern rather than assuming a tighter budget is always worse. The 500 ms row is also an independent replicate of the 20% semantic arm: it scored 86.9% overall with 40 budget skips, versus 82.8% and 83 in the one-pass share sweep. The spread is real burst sensitivity, so single-pass rows are quoted to roughly ±4 points rather than to a tenth.
The old sweep that plotted 250/500/1000 while all three artifacts recorded 500 ms is superseded and quarantined; it is not a budget result.

## What is and is not claimed

- The **repeat** class is dominated by exact/alias hits once the first occurrence has warmed an entry. A high repeat number is not evidence of semantic recall; the semantic-arm first-sight class is.
- The **exact-only arm** is the control for semantic value: it can hit only exact text or a recorded alias, so its first-sight paraphrase hit rate is zero by construction. The gap between the exact and semantic arms is the part of the hit rate that actually required an embedding.
- **Cold is worse than no cache** (median p50 489.1 ms vs 136.5 ms) because every miss pays an embedding. That is the price of the semantic path.
- **Repeat traffic** (all 160 prompts pre-warmed): 100% hit, 0 upstream calls, wall 0.67 s vs 5.90 s cache-off (8.9×), TTFT p50 41 ms vs 137 ms.
- At 25 concurrent and 20% repeat share, wall time is bypass 27.07 s, exact 10.03 s, semantic 10.59 s. The exact-only arm is the control; comparing it with the semantic arm at every share is how the embedding cost shows up: 20%: exact 10.03 s, semantic 10.59 s; 50%: exact 8.89 s, semantic 8.53 s; 80%: exact 7.42 s, semantic 7.56 s. At 80%, semantic was slower than exact-only (7.56 s vs 7.42 s).
- Across the semantic arm, **end-to-end first-sight paraphrase hit is 18.3%–30.8%**; among lookups that actually ran it is **39.1%–43.5%**, with **28–64 budget skips per share**. Later repeats of the same text hit **85.0%–92.3%**. At 80%, 28 of 120 first-sight lookups were budget-skipped; the 92 that ran hit 39.1% of the time, so the end-to-end first-sight rate understates attempted recall.
- Arm 4 is generated only from artifacts whose recorded live budget matches the directory label; a mismatch aborts the report. The pre-fix sweep that plotted 250/500/1000 ms while every artifact recorded 500 ms is quarantined under `bench/results/eks/invalid_budget_2026-11-22/` and excluded.
- Wrong hits are excluded from precision; distinct wrong (request group, answered group) pairs are reported per class so repeated errors cannot inflate or hide the count.
- Connect retries are part of each arm's summary. A nonzero value would mean a connection failure was retried, not silently dropped.

## Method

- Load generator, mock upstream, and both Redis instances run on a dedicated auxiliary node; the two service nodes run only gateway and embedding. CPU is reported above.
- 25 connections opened before each arm, then counters reset.
- Cost is modelled at $0.15 / $0.60 per million tokens against a free mock. It is an equivalent, not a bill.
- Absolute latency is a lab number (mock upstream, fixed TTFT). Ratios are the result.

Reproduce: `bash scripts/budget_sweep.sh` and `python bench/eks_load.py --phase all`.

