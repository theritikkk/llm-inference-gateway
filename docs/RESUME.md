# Resume bullets

Every number is traceable to `docs/RESULTS.md` and the artifacts under
`bench/results/`. If a figure is not there, do not use it.

## One-line summary

> Built an OpenAI-compatible LLM gateway (FastAPI, Redis, FastEmbed) with a
> measured semantic cache. Paraphrase-only precision **97–100%** at threshold
> 0.84 on a 40-group adversarial corpus plus a fresh holdout; **38–47% paraphrase
> recall in paraphrase-only calibration**; wrong answers **1.2–3.1%** on
> deliberate hard negatives. On a 3-node EKS test (25 concurrent, mock
> upstream), the cache cut wall time **8.9× on repeat traffic** (`0.67 s` vs
> `5.90 s`), and on a flush-verified three-class sweep at 20–80% repeat share,
> semantic beat exact-only by **5.6–9.8 points** overall; **attempted first-sight
> paraphrase recall was 39.1–43.5%** (**18.3–30.8% end-to-end** due to budget
> skips, vs **0% for exact-only**). Cold starts are slower than no cache, the
> warm 160-prompt burst is only 3% faster than cache-off, and the report says so.

## Tight bullets

- Semantic cache at cosine 0.84: **97.9% precision / 38.3% recall** on
  paraphrase-only evaluation (46/47 and 46/120), **100% precision on a fresh
  holdout** (21/21, 95% CI 84.5–100). Guards cost recall and add no precision
  at this threshold — reported rather than hidden.
- Repeat traffic on EKS: **100% hit, p50 41.2 ms / p95 90.1 ms vs 136.5 /
  207.6 ms** cache-off, **0 upstream calls**, **8.9× faster wall clock**
  (`0.67 s` vs `5.90 s`).
- Three-class repeat-share sweep on EKS (20/50/80% share, bypass vs exact-only vs
  semantic, generation-fenced flushes): semantic reaches **82.8% / 86.6% /
  88.8%** overall versus **73.0% / 77.8% / 83.2%** for exact-only
  (**+9.8 / +8.8 / +5.6** points). **Attempted first-sight paraphrase recall is
  39.3% / 43.5% / 39.1%** (**18.3% / 30.8% / 30.0% end-to-end**, `64 / 35 / 28`
  budget skips, **94.4–97.3% first-sight precision**, `1–2` distinct wrong
  pairs); exact-only is **0.0%** by construction. Semantic also lifts
  repeat-paraphrase hit to **92.3% / 91.4% / 85.0%** vs **81.5% / 79.3% /
  65.0%** exact-only. Wall clock is a tradeoff: exact-only is faster at 20%
  (`10.03` vs `10.59 s`), semantic is faster at 50% (`8.53` vs `8.89 s`), and
  exact-only is marginally faster at 80% (`7.42` vs `7.56 s`).
- Upstream latency curve at 200/800/2000 ms (80% repeat share): wall-time gain
  **4.2× / 6.0× / 7.3×** (`29.68 → 7.09 s`, `48.92 → 8.21 s`,
  `87.25 → 11.99 s`); mean end-to-end `2719.2 → 316.8 ms` at 2 s upstream.
- Semantic-lookup budget sweep (250/500/1000 ms, ConfigMap-verified per point,
  clean flushes, 20% share): **250 → 500 → 1000 ms** cuts budget skips
  **232 → 40 → 0**, raises first-sight paraphrase hits **7.5% → 28.3% → 40.8%**
  (`45.0% / 38.2% / 40.8%` attempted recall; the 250 ms figure is only 20
  attempted lookups), lifts overall hit rate **67.9% → 86.9% → 90.4%**, and
  cuts wall time **13.38 s → 8.97 s → 8.76 s**. The 500 ms row is an independent
  replicate of the 20% semantic arm (`86.9%` vs `82.8%`), which is why
  single-pass rows are quoted to about ±4 points.
- Topology: **3× t4g.small** — two service nodes run one gateway and one
  embedding replica each; a third node runs the generator, mock upstream, and
  both Redis instances. CPU peaks in a 1-rep probe: gateway **252 / 500 m**,
  embedding **387 / 1000 m**, bench **141 / 700 m**. Neither service is
  CPU-saturated; the 500 ms budget skips come from single-worker inference
  serialisation and burst arrival, not a CPU ceiling. The earlier co-located
  topology did hit the embedding limit (`854–999 m`).

## Expanded

**LLM Inference Gateway** — Python 3.12, FastAPI, Redis 7, FastEmbed (BGE-small
384d), Prometheus, EKS. 121 tests.

- OpenAI-compatible streaming proxy; failover only before the first token;
  in-band `event: error` after headers; truncated streams never cached.
- Semantic cache with numeric / negation / antonym guards, exact-match fast
  path, alias **pointers** with a shorter TTL and a delete endpoint.
- Lookup budget scoped to embedding only; skipped lookups are stored from a
  bounded background queue so the cache still warms.
- Multi-instance on one Redis: cross-instance hit, cross-instance single-flight
  (24 concurrent prompts → 1 upstream call), global token bucket (burst 8 →
  8 allowed, 12× 429).
- Embedding as its own Deployment with its own queue and metrics.
- Per-tenant Redis Lua buckets plus an **atomic** in-process paid-call ceiling
  that still serves free backends when the ceiling is reached.
- Admin dashboard behind a random session id (HttpOnly, SameSite=Strict),
  throttled login, no token in any URL.
- Load generator, mock upstream, and Redis run on a dedicated auxiliary node;
  the report is generated from artifacts, with min/median/max across 3 shuffled
  repetitions.

## Do not say

- "95% cache hit rate" — false.
- "43–54% of unseen paraphrases" — retracted. The old EKS figure mixed
  first-sight requests with later repeats; the three-class, flush-verified
  re-measurement replaced it. The `final2` and `final3` runs are archived under
  `bench/results/archive/`; only `final4` is published.
- "The old 250 ms sweep proves X" — retracted: every artifact in that sweep
  recorded a live budget of 500 ms. The valid 2026-12-01 sweep does show 250 ms
  cutting the hit rate to **67.9%** with **232** budget skips, versus **86.9%**
  and **40** at 500 ms.
- "The cache always wins" — cold starts are slower than no cache, and the warm
  160-prompt burst is only 3% faster than cache-off (`5.71` vs `5.90 s`) because
  most of its first-sight lookups hit the budget.
- "100% upstream calls eliminated" without "100%-repeat workload".
- "$X saved" — the dollar column is modelled against a free mock. Say
  "upstream calls avoided".
- "The embedder is CPU-saturated" — false on the isolated 3-node topology:
  peak **387 / 1000 m** (39%). The constraint is single-worker inference
  serialisation and burst arrival. The older co-located run did hit 85–100%.
- Any single-run number without its range. The warm arm spans **35.0–46.2%**,
  and single-pass share rows are ±4 points.

## Interview answers

**Why not LiteLLM?** It ships a semantic cache with a threshold, budgets and
router fallbacks. I built and measured my own to understand the tradeoffs, and
I publish the failure modes: ~38% paraphrase recall, 1–3% wrong answers,
worse-than-baseline cold starts, and a cache whose hit rate depends on how
often traffic repeats.

**Upstream dies after headers?** `event: error` + `[DONE]`, no splice, no cache
write. Status stays 200 because it already left.

**False-positive hit?** Guards + threshold + end-to-end attribution. Wrong hits
are errors in the report. Aliases preserve the original similarity, expire
sooner, and can be deleted.

**Stampede?** Single-flight on nearest-neighbour keys, `SET NX PX`, TTL
takeover. A budget-exceeded lookup does not join a flight, so a bounded skip
cannot turn into a long queue.
