# Measured results

Two environments, never mixed. Every number is traceable to the artifact named.

| environment | hardware | artifacts |
|---|---|---|
| **Laptop** | 8-core arm64, FastEmbed in-process, local Redis | `bench/results/experiment.md`, `bench/results/calibration.md` |
| **EKS** | 3× t4g.small (2 vCPU each): two service nodes with gateway 2 replicas + embedding 2 replicas, one auxiliary node for generator/mock/Redis; separate Redis for cache and coordination | `bench/results/eks/eks_experiment.md` |

Shared: 40-group adversarial corpus, mock upstream, threshold 0.84, TTFT
measured at the client.

---

## 1. Semantic quality (laptop)

Paraphrase-only, so canonical self-matches cannot inflate precision. Counts with
95% Wilson intervals, because 45 samples is not a percentage.

At threshold **0.84** (`bench/results/calibration.md`):

| corpus | precision (no guards) | recall (no guards) | precision (guards) | recall (guards) |
|---|---|---|---|---|
| tuning, 40 groups | 46/47 = 97.9% (88.9–99.6) | 46/120 = 38.3% | 44/45 = 97.8% | 44/120 = 36.7% |
| holdout, 15 groups | 21/21 = 100% (84.5–100) | 21/45 = 46.7% | 19/19 = 100% (83.2–100) | 19/45 = 42.2% |
| combined, 55 canonicals | 67/69 = 97.1% (90.0–99.2) | 67/165 = 40.6% | 63/65 = 96.9% | 63/165 = 38.2% |

AUROC against the best wrong neighbour: **0.807** tuning, **0.891** holdout,
**0.788** combined.

**The guards do not earn their keep at 0.84.** They reject 2–4 correct hits and
0 wrong hits on all three sets, so precision is flat and recall drops. At lower
thresholds (0.70) they buy ~2.5 pp of precision, which on 120 samples is three
examples. They are kept for specific error classes (p95 vs p99, enable vs
disable), not for the aggregate number.

The combined row is the fairer test: holdout paraphrases face all 55 canonicals
as distractors, not just 15.

---

## 2. EKS: cache off vs on

25 concurrent, 160 requests per pass, 3 repetitions, shuffled arm order, clean
generation-fenced flushes (`entries_after_flush = 0`, `writer_drained = True`).
`bench/results/eks/eks_experiment.md`. Cells are median `[min, max]`.

| arm | hit | hit precision | TTFT p50 | TTFT p95 | mean e2e | wall | upstream | budget skips |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| cache off | 0.0% [0.0, 0.0] | — | 136.5 [134.8, 140.6] ms | 207.6 [204.1, 211.7] ms | 851.1 [849.4, 863.8] ms | 5.90 [5.87, 5.98] s | 160 | 0 |
| cold cache | 16.2% [9.4, 20.0] | 88.5% [87.5, 93.3] | 489.1 [455.2, 612.8] ms | 681.5 [676.7, 687.3] ms | 1049.8 [1024.8, 1197.4] ms | 7.40 [7.16, 8.23] s | 134 [128, 145] | 42 [32, 86] |
| 40 canonicals pre-warmed | 43.1% [35.0, 46.2] | 97.3% [96.4, 98.6] | 485.4 [369.7, 562.8] ms | 697.2 [675.5, 702.6] ms | 814.8 [747.0, 904.8] ms | 5.71 [5.49, 6.27] s | 91 [86, 104] | 55 [40, 74] |
| repeat traffic (hot cache) | 100.0% | 100.0% | 41.2 [39.5, 73.7] ms | 90.1 [88.7, 109.9] ms | 94.9 [87.0, 102.8] ms | **0.67 s** | **0** | 0 |

Repeat traffic is **8.9× faster wall clock** than cache-off (`0.67 s` vs
`5.90 s`) with zero upstream calls. It is an exact/alias effect, not semantic
recall. Alias TTL is 900 s.

Cold is **worse** than cache-off: every miss pays an embedding (`489.1 ms` vs
`136.5 ms` median p50 TTFT; `7.40 s` vs `5.90 s` wall).

The warm row is **budget-bound and burst-sensitive**: 120 distinct paraphrases
arrive with no repeats to pace them, and 40–74 of the 120 first-sight lookups
hit the 500 ms budget in each rep. Warm reaches `43.1%` (range `35.0–46.2%`)
and is only 3% faster wall-clock than cache-off (`5.71 s` vs `5.90 s`) because
every miss still pays an embedding plus an upstream call. The share sweep in
section 3 is the better test of semantic value because repeats pace the
first-sight arrivals; the 500 ms budget point in section 5 is an independent
replicate of that share workload and differs by about four points, so treat
single-pass rows as ±4 points.

---

## 3. EKS: repeat-share sweep

800 requests per arm at 20%, 50%, and 80% repeat share, 25 concurrent, clean
generation-fenced flushes between every arm (`entries_after_flush = 0`,
`aliases_after_flush = 0`, `cluster_writer_pending = 0`). Run order per share:
`bypass`, `semantic`, then `exact` (`x-gateway-cache-mode: exact`, exact + alias
only). Artifact: `bench/results/eks/eks_experiment.md`.

| repeat share | arm | hit | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | upstream | wrong pairs | hit precision |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 20% | bypass | 0.0% | 128.5 | 181.8 | 834.1 | 27.07 | 800 | 0 | — |
| 20% | exact | 73.0% | 58.0 | 209.8 | 299.1 | 10.03 | 216 | 0 | 100.0% |
| 20% | semantic | 82.8% | 53.6 | 673.0 | 329.9 | 10.59 | 138 | 3 | 98.3% |
| 50% | bypass | 0.0% | 129.3 | 176.8 | 831.7 | 26.96 | 800 | 0 | — |
| 50% | exact | 77.8% | 44.8 | 205.4 | 260.1 | 8.89 | 178 | 0 | 100.0% |
| 50% | semantic | 86.6% | 45.9 | 657.7 | 264.1 | 8.53 | 107 | 2 | 99.4% |
| 80% | bypass | 0.0% | 128.8 | 178.8 | 831.8 | 26.87 | 800 | 0 | — |
| 80% | exact | 83.2% | 41.1 | 211.1 | 213.5 | 7.42 | 134 | 0 | 100.0% |
| 80% | semantic | 88.8% | 35.4 | 617.5 | 214.2 | 7.56 | 90 | 2 | 99.6% |

Three-class decomposition and lookup accounting on `first_sight_paraphrase`
(`n = 120` per share; exact and semantic arms only; bypass is 0% across all
classes):

| repeat share | arm | prewarmed exact | first-sight para (e2e) | attempted (of 120) | attempted recall | budget skips | sem-disabled skips | repeat para | fs precision | wrong pairs |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 20% | exact | 100.0% | 0.0% | 0 | — | 0 | 120 | 81.5% | — | 0 |
| 20% | semantic | 100.0% | 18.3% (22) | 56 | 39.3% | 64 | 0 | 92.3% | 95.5% | 1 |
| 50% | exact | 100.0% | 0.0% | 0 | — | 0 | 120 | 79.3% | — | 0 |
| 50% | semantic | 100.0% | 30.8% (37) | 85 | 43.5% | 35 | 0 | 91.4% | 97.3% | 1 |
| 80% | exact | 100.0% | 0.0% | 0 | — | 0 | 120 | 65.0% | — | 0 |
| 80% | semantic | 100.0% | 30.0% (36) | 92 | 39.1% | 28 | 0 | 85.0% | 94.4% | 2 |

What this establishes:

- **Semantic beats exact-only at every share, by less as repeats dominate.**
  Overall hit rate is `82.8% / 86.6% / 88.8%` for semantic versus
  `73.0% / 77.8% / 83.2%` for exact-only, a `+9.8 / +8.8 / +5.6` point gap.
  Exact-only is a strong baseline because most repeat traffic is exact or alias;
  `91–94%` of all semantic-arm hits are exact/alias, and only `6–9%` are
  semantic hits.
- **Semantic also lifts the repeat-paraphrase class**, `92.3% / 91.4% / 85.0%`
  versus `81.5% / 79.3% / 65.0%` for exact-only. An alias only covers text that
  was seen verbatim; a reworded repeat still needs the semantic path.
- **The wall-clock tradeoff is not uniform.** At 20% share exact-only is faster
  (`10.03 s` vs `10.59 s`), at 50% semantic is faster (`8.53 s` vs `8.89 s`),
  and at 80% exact-only is marginally faster (`7.42 s` vs `7.56 s`). The
  semantic lookup costs an embedding on first sight; at higher repeat shares
  that cost is amortised or reversed.
- **First-sight attempted paraphrase recall is steady at ~39–44%.** Exact-only
  is `0.0%` by construction; semantic attempted recall is `39.3%` (`22/56`),
  `43.5%` (`37/85`), and `39.1%` (`36/92`). End-to-end first-sight hit is
  `18.3% / 30.8% / 30.0%` because `64 / 35 / 28` first-sight lookups hit the
  500 ms budget. The gap between attempted and end-to-end is the budget, not a
  wrong answer.
- The pre-fix repeat-share numbers (`43–54%` unseen-paraphrase hit) mixed first
  occurrences with later repeats and lacked a fenced flush; they are withdrawn
  and kept out of the repository (gitignored `bench/results/archive/`).

---

## 4. EKS: upstream latency curve

At 80% repeat share (800 requests, 25 concurrent, 500 ms budget, clean
generation-fenced flushes; `bench/results/eks/eks_experiment.md`):

| upstream TTFT | bypass wall | semantic wall | wall gain | bypass mean e2e | semantic mean e2e | semantic hit |
|---:|---:|---:|---:|---:|---:|---:|
| 200 ms | 29.68 s | 7.09 s | **4.2×** | 917.1 ms | 198.9 ms | 89.9% |
| 800 ms | 48.92 s | 8.21 s | **6.0×** | 1520.0 ms | 225.0 ms | 90.6% |
| 2000 ms | 87.25 s | 11.99 s | **7.3×** | 2719.2 ms | **316.8 ms** | 90.8% |

As upstream latency grows, cache bypass scales linearly with upstream TTFT while
the semantic arm stays near `7.1–12.0 s` wall time and `199–317 ms` mean
end-to-end latency. The gap widens because a cached hit never waits for the
upstream first token.

---

## 5. EKS: semantic-lookup time budget

The budget bounds **only the embedding step**. Exact and alias lookups are never
bounded, and a skipped lookup is stored from a bounded background queue. Each
point ran at 20% repeat share (800 requests, 25 concurrent) after patching the
`gateway-config` ConfigMap, rolling out the gateway Deployment (`kubectl rollout restart deployment/gateway`), and verifying `/admin/config`
before rollout, after rollout, and after the run (`entries_after_flush = 0`,
`entries_at_start = 40`, `writers_at_start = 0`):

| budget ms | hit | first-sight attempted | first-sight attempted recall | budget skips | first-sight para | repeat para | first-sight precision | repeat precision | wrong pairs fs/repeat | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | upstream |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | 67.9% | 20/120 | 45.0% | 232 | 7.5% | 71.9% | 77.8% | 97.1% | 2/4 | 44.5 | 441.5 | 394.7 | 13.38 | 257 |
| 500 | 86.9% | 89/120 | 38.2% | 40 | 28.3% | 96.3% | 94.1% | 98.2% | 2/2 | 57.8 | 647.5 | 268.7 | 8.97 | 105 |
| 1000 | 90.4% | 120/120 | 40.8% | 0 | 40.8% | 98.8% | 95.9% | 98.2% | 2/2 | 69.1 | 787.1 | 262.5 | 8.76 | 77 |

The shipped default is **500 ms**. Raising the budget from 250 ms to 500 ms
to 1000 ms cuts budget skips monotonically (`232 → 40 → 0`), lifts first-sight
paraphrase hit (`7.5% → 28.3% → 40.8%`), raises overall hit rate
(`67.9% → 86.9% → 90.4%`), and drops wall time (`13.38 s → 8.97 s → 8.76 s`).
The 250 ms point is severe: only `20/120` first-sight lookups ran, and its
`45.0%` attempted recall is a 20-sample number, not a stable rate. First-sight
precision at 250 ms is only `77.8%` (7/9 hits, 2 distinct wrong pairs), so the
tighter budget also leaves much less evidence for precision; 500 and 1000 ms are
`94.1%` and `95.9%`. At 250 ms the arm also ended with `74` background writers,
so it was still paying off the embedding backlog when the measurement stopped;
500 and 1000 ms ended with `0`.

The 500 ms point is also an independent replicate of the 20% semantic arm in
section 3: it scored `86.9%` with `40` skips versus `82.8%` with `83` skips in
the one-pass share sweep. That spread is real burst sensitivity, so single-pass
rows are quoted to roughly ±4 points. The pre-fix 250/500/1000 ms artifacts that
all recorded a live budget of 500 ms are excluded and kept out of the
repository (gitignored `bench/results/archive/`).

---

## 6. Bottleneck

CPU peaks from a separate 1-rep probe of the same 25-concurrent suite
(`kubectl top` every 2 s, 16 samples; artifact
`bench/results/eks/cpu_probe.json`):

| pod | peak | limit | share of limit |
|---|---:|---:|---:|
| gateway | 252 m | 500 m | 50% |
| embedding | 387 m | 1000 m | 39% |
| bench (load generator) | 141 m | 700 m | 20% |
| mock upstream | 94 m | 500 m | 19% |

The 3-rep headline run was not instrumented for CPU, so these peaks are from
the probe, not from those exact requests. **Neither service is CPU-saturated.**
The budget skips are not a CPU ceiling: each embedding pod runs a single
inference worker (`EMBEDDING_WORKERS=1`) with an 8-text / 4 ms micro-batch
window, and a burst of 25 first-sight requests can queue behind that worker even
at 39% CPU. The gateway is at half its 500 m limit, also not the constraint.

The earlier co-located topology did hit the embedding CPU limit (`854–999 m` of
`1000 m`) because the generator, mock upstream, and both Redis instances shared
the same two nodes. Moving them to the dedicated `ng-aux` node removed that
contention; the remaining limit is inference serialisation and burst arrival.
More embedding replicas, a second worker per pod, or a larger batching window
would raise burst throughput. The service is already separate so it can scale
independently; the test used two service nodes, and the auxiliary node keeps
generator and Redis load off them.

## 6b. Real model (gemma3:4b)

The same 160-prompt corpus (40 topic groups, canonical + 3 paraphrases),
served by a real model instead of the mock: Ollama `gemma3:4b` on an Apple M3
(Metal, `OLLAMA_NUM_PARALLEL=4`), gateway with Redis on the laptop, 4 concurrent
clients, `max_tokens` 256, temperature 0, threshold 0.84, bge-small embedder.
Raw rows: `bench/results/real_model/`. Reproduce with
`GATEWAY_REDIS_URL=redis://127.0.0.1:6390/0 MAX_TOKENS=256 CONCURRENCY=4 OLLAMA_CONCURRENCY=4 OUT=bench/results/real_model bash scripts/real_bench.sh`.

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 1603 ms | 2763 ms | 19946 ms | 59301 ms | 966.2 s | 160 | 0 | 0 |
| cold | 25.0% | 1474 ms | 2658 ms | 13167 ms | 51024 ms | 648.9 s | 120 | 5 | 0 |
| repeat | 96.9% | 8 ms | 23 ms | 12 ms | 33 ms | 69.4 s | 5 | 5 | 0 |

- Repeat traffic: 13.9× less wall time, 160 → 5 upstream calls, hit TTFT p50 8 ms.
  The 5 remaining calls are the 10 answers that hit `max_tokens` (`finish_reason: length`)
  in the cold pass, minus those served from a paraphrase that had completed.
- Cold: 26 of 91 paraphrases were served the right answer from an earlier prompt
  of the same group.

**Why an earlier 64-token run capped repeat hits at 48.8%.** A first run
(in-memory store, `max_tokens` 64; `bench/results/real_model/in_memory_64tok/`)
reached only 48.8% on repeat traffic. At 64 tokens, 103 of 160 answers were cut
off at the limit. The gateway never caches a truncated answer (by design: a
cut-off answer replayed to the next user is a wrong answer), so those prompts
miss every time. At 256 tokens only 10 of 160 were truncated, and the repeat hit
rate rose to 96.9%. The limit was the token budget, not the cache.

**Wrong-group hits.** A wrong hit is attributed by matching the replayed text to
the group that produced it, not guessed from similarity. In the 64-token run:
g09 (`g09-c`, `g09-p2`) was served g11's answers and g14 (`g14-c`, `g14-p3`)
g13's, at similarities 0.85–0.93 against a 0.84 threshold. In the Redis run:
`g13-p2` ← g14 (0.903), `g02-c` ← g01 (0.887), `g25-p1` ← g19 (0.867),
`g23-p1` ← g21 (0.855), `g40-p1` ← g21 (0.843); the same 5 pairs repeat on
replay, so 5 of 155 repeat hits (3.2%) were wrong. Neighbouring topics
(g13/g14, g09/g11) sit above the threshold in bge-small space; the numeric,
negation and antonym guards do not cover them. A higher threshold or a larger
embedder trades recall for these (see `bench/results/sweep.md`; the PAWS/QQP
sweep in `docs/PAPER_EVAL.md` measures it on held-out data).

---

## 7. Reproduce

```bash
make bench && make calibrate                     # laptop + calibration/holdout

python bench/eks_load.py --phase all \
  --base-url http://gateway-lb.llm-gateway.svc \
  --mock-admin http://mock-admin.llm-gateway.svc:9101 \
  --concurrency 25 --reps 3
python bench/eks_report.py                       # report from artifacts only
bash scripts/budget_sweep.sh                     # 250/500/1000 ms
bash scripts/cpu_probe.sh                        # 1-rep suite, 2 s CPU samples
```
