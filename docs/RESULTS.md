# Measured results

Two environments, never mixed. Every number is traceable to the artifact named.

| environment | hardware | artifacts |
|---|---|---|
| **Laptop** | 8-core arm64, FastEmbed in-process, local Redis | `bench/results/experiment.md`, `bench/results/calibration.md` |
| **EKS** | 2× t4g.small (2 vCPU each), gateway 2 replicas, embedding 2 replicas, separate Redis for cache and coordination | `bench/results/eks/eks_experiment.md` |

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
| cache off | 0.0% [0.0, 0.0] | — | 134.4 [131.6, 140.9] ms | 243.0 [186.0, 306.9] ms | 856.1 ms | 5.97 s | 160 | 0 |
| cold cache | 15.6% [3.8, 23.1] | 83.3% | 432.3 [333.8, 637.6] ms | 688.2 [654.2, 728.4] ms | 1130.8 ms | 7.88 s | 135 | 48 [2, 121] |
| 40 canonicals pre-warmed | 34.4% [29.4, 54.4] | 100.0% | 622.7 [280.1, 631.3] ms | 714.3 [612.1, 719.4] ms | 930.0 ms | 6.91 s | 105 | 87 [6, 102] |
| repeat traffic (hot cache) | 100.0% | 100.0% | 49.6 [49.5, 55.8] ms | 138.9 [95.6, 190.2] ms | 109.7 ms | **0.72 s** | **0** | 0 |

Repeat traffic is **8.3× faster wall clock** than cache-off (`0.72 s` vs
`5.97 s`) with zero upstream calls. It is an exact/alias effect, not semantic
recall. Alias TTL is 900 s.

Cold is **worse** than cache-off: every miss pays an embedding (`432.3 ms` vs
`134.4 ms` median p50 TTFT).

The warm arm ranges `29.4–54.4%` across repetitions (`6–102` budget skips). Cold
and warm rows are budget-bound because 120 distinct paraphrases arrive without
repeats to pace them; on 2 vCPU the embedder saturates, and the table keeps the
102-skip pass in the range rather than dropping it.

---

## 3. EKS: repeat-share sweep

800 requests per arm at 20%, 50%, and 80% repeat share, 25 concurrent, clean
generation-fenced flushes between every arm (`entries_after_flush = 0`,
`aliases_after_flush = 0`, `cluster_writer_pending = 0`; the generation fence
dropped `38` stale queued writes on 20% exact, `107` on 50% exact, and `25` on
80% semantic). Run order per share: `bypass`, `semantic`, then `exact`
(`x-gateway-cache-mode: exact`, exact + alias only). Artifact:
`bench/results/eks/eks_experiment.md`.

| repeat share | arm | hit | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | upstream | wrong pairs | hit precision |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 20% | bypass | 0.0% | 129.4 | 177.7 | 840.0 | 27.20 | 800 | 0 | — |
| 20% | exact | 66.8% | 54.0 | 204.9 | 360.6 | 12.22 | 266 | 0 | 100.0% |
| 20% | semantic | 69.5% | 35.2 | 674.8 | 474.4 | 15.81 | 244 | 2 | 98.0% |
| 50% | bypass | 0.0% | 129.6 | 175.6 | 843.9 | 27.30 | 800 | 0 | — |
| 50% | exact | 72.0% | 44.2 | 216.0 | 291.0 | 9.86 | 224 | 0 | 100.0% |
| 50% | semantic | 72.0% | 34.6 | 669.0 | 413.6 | 13.79 | 224 | 2 | 99.5% |
| 80% | bypass | 0.0% | 129.0 | 178.9 | 849.0 | 27.44 | 800 | 0 | — |
| 80% | exact | 83.1% | 39.7 | 200.6 | 213.4 | 7.46 | 135 | 0 | 100.0% |
| 80% | semantic | 91.1% | 48.9 | 380.7 | 187.1 | 6.61 | 71 | 3 | 99.5% |

Three-class decomposition and lookup accounting on `first_sight_paraphrase`
(`n = 120` per share; exact and semantic arms only; bypass is 0% across all
classes):

| repeat share | arm | prewarmed exact | first-sight para (e2e) | attempted (of 120) | attempted recall | budget skips | sem-disabled skips | repeat para | fs precision | wrong pairs |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 20% | exact | 100.0% | 0.0% | 0 | — | 0 | 120 | 71.9% | — | 0 |
| 20% | semantic | 100.0% | 12.5% (15) | 39 | 38.5% | 81 | 0 | 73.3% | 86.7% | 2 |
| 50% | exact | 100.0% | 0.0% | 0 | — | 0 | 120 | 62.9% | — | 0 |
| 50% | semantic | 100.0% | 9.2% (11) | 29 | 37.9% | 91 | 0 | 58.9% | 100.0% | 0 |
| 80% | exact | 100.0% | 0.0% | 0 | — | 0 | 120 | 62.5% | — | 0 |
| 80% | semantic | 100.0% | 40.8% (49) | 120 | 40.8% | 0 | 0 | 100.0% | 93.9% | 3 |

What this establishes:

- **Exact-only captures most of the repeat benefit, and the 500 ms budget binds
  at lower repeat shares.** At 20% repeat share under a 500 ms budget, semantic
  gets `556/800` hits (`160` prewarmed + `15` first-sight semantic + `381` repeat
  paraphrases: `367` exact/alias + `14` semantic); `527/556` (`94.8%`) are exact
  or alias hits, `29/556` (`5.2%`) are semantic, and `202` requests hit the
  500 ms lookup budget so exact-only (`534/800`, `66.8%`, `12.22 s`) finishes
  faster than semantic (`15.81 s`). At 80% repeat share, `0` lookups hit the
  budget, semantic reaches `91.1%` (`729/800`) vs `83.1%` (`665/800`) exact-only,
  and finishes faster (`6.61 s` vs `7.46 s`).
- **First-sight attempted paraphrase recall is steady at ~38–41%.** Exact-only
  is `0.0%` by construction; semantic attempted recall is `38.5%` (`15/39`),
  `37.9%` (`11/29`), and `40.8%` (`49/120`), matching paraphrase-only calibration.
- The pre-fix repeat-share numbers (`43–54%` unseen-paraphrase hit) mixed first
  occurrences with later repeats and lacked a fenced flush; they are withdrawn
  and quarantined under `bench/results/eks/invalid_run_2026-11-22/`.

---

## 4. EKS: upstream latency curve

At 80% repeat share (800 requests, 25 concurrent, 500 ms budget, clean
generation-fenced flushes; `bench/results/eks/eks_experiment.md`):

| upstream TTFT | bypass wall | semantic wall | wall gain | bypass mean e2e | semantic mean e2e | semantic hit |
|---:|---:|---:|---:|---:|---:|---:|
| 200 ms | 30.31 s | 6.77 s | **4.5×** | 934.9 ms | 190.7 ms | 90.6% |
| 800 ms | 49.13 s | 12.04 s | **4.1×** | 1524.9 ms | 327.1 ms | 86.5% |
| 2000 ms | 87.44 s | 14.67 s | **6.0×** | 2725.4 ms | **405.8 ms** | 88.5% |

As upstream latency grows, cache bypass scales linearly with upstream TTFT while
the semantic arm stays near `6.8–14.7 s` wall time and `191–406 ms` mean
end-to-end latency.

---

## 5. EKS: semantic-lookup time budget

The budget bounds **only the embedding step**. Exact and alias lookups are never
bounded, and a skipped lookup is stored from a bounded background queue. Each
point ran at 20% repeat share (800 requests, 25 concurrent) after patching the
`gateway-config` ConfigMap, rolling out `deploy/gateway`, and verifying `/admin/config`
before rollout, after rollout, and after the run (`entries_after_flush = 0`,
`entries_at_start = 40`, `writers_at_start = 0`, `writers_at_end = 0`):

| budget ms | hit | first-sight attempted | first-sight attempted recall | budget skips | first-sight para | repeat para | para precision | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | upstream |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 250 | 79.8% | 32/120 | 46.9% | 134 | 12.5% | 89.0% | 97.2% | 56.7 | 455.9 | 317.6 | 10.25 | 162 |
| 500 | 89.8% | 112/120 | 40.2% | 8 | 37.5% | 98.7% | 98.5% | 78.8 | 566.7 | 254.3 | 8.55 | 82 |
| 1000 | 90.0% | 120/120 | 40.8% | 0 | 40.8% | 98.3% | 98.5% | 69.0 | 530.1 | 244.7 | 7.92 | 80 |

The shipped default is **500 ms**. Raising the budget from 250 ms to 500 ms
to 1000 ms cuts budget skips monotonically (`134 → 8 → 0`), lifts first-sight
paraphrase hit (`12.5% → 37.5% → 40.8%`), raises overall hit rate
(`79.8% → 89.8% → 90.0%`), and drops wall time (`10.25 s → 8.55 s → 7.92 s`).
The pre-fix 250/500/1000 ms artifacts that all recorded a live budget of 500 ms
are quarantined under `bench/results/eks/invalid_budget_2026-11-22/` and
excluded.

---

## 6. Bottleneck

CPU peaks from a separate 1-rep probe of the same 25-concurrent suite
(`kubectl top` every 2 s, 75 samples; artifact
`bench/results/eks/cpu_probe.json`):

| pod | peak | limit | share of limit |
|---|---:|---:|---:|
| gateway | 276 m | 500 m | 55% |
| embedding | 854 m | 1000 m | 85% |
| bench (load generator) | 69 m | 700 m | 10% |

The 3-rep headline run was not instrumented for CPU, so these peaks are from
the probe, not from those exact requests. They still locate the constraint:
embedding is at 85% of its limit while the gateway is at 55%. At 50 concurrent
the earlier run collapsed — repeat p95 TTFT 5.66 s and cache-off p95 9.70 s
(`bench/results/eks_experiment.md`) — which is why the corrected run uses 25.
The binding constraint is embedding capacity: more replicas, a smaller model,
or a GPU. The service is already separate so it can scale independently; this
account's vCPU quota (8, fully used) is what limited the test.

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
```
