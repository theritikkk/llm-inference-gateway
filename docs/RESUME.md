# Resume bullets

Every number is traceable to `docs/RESULTS.md` and the artifacts under
`bench/results/`. If a figure is not there, do not use it.

## One-line summary

> Built an OpenAI-compatible LLM gateway (FastAPI, Redis, FastEmbed) with a
> measured semantic cache. Paraphrase-only precision **97–100%** at threshold
> 0.84 on a 40-group adversarial corpus plus a fresh holdout; **38–47% paraphrase
> recall in paraphrase-only calibration**; wrong answers **1.2–3.1%** on
> deliberate hard negatives. On a 2-node EKS test (25 concurrent, mock
> upstream), the cache cut wall time **8.3× on repeat traffic** (`0.72 s` vs
> `5.97 s`), and on a flush-verified three-class sweep at 20–80% repeat share,
> **attempted first-sight paraphrase recall was 37.9–40.8%** (**9.2–40.8%
> end-to-end** due to budget skips, vs **0% for exact-only**). Cold starts are
> slower than no cache, and the report says so.

## Tight bullets

- Semantic cache at cosine 0.84: **97.9% precision / 38.3% recall** on
  paraphrase-only evaluation (46/47 and 46/120), **100% precision on a fresh
  holdout** (21/21, 95% CI 84.5–100). Guards cost recall and add no precision
  at this threshold — reported rather than hidden.
- Repeat traffic on EKS: **100% hit, p50 49.6 ms / p95 138.9 ms vs 134.4 /
  243.0 ms** cache-off, **0 upstream calls**, **8.3× faster wall clock**
  (`0.72 s` vs `5.97 s`).
- Three-class repeat-share sweep on EKS (20/50/80% share, bypass vs exact-only vs
  semantic, generation-fenced flushes): **attempted first-sight paraphrase recall
  37.9–40.8%** (**9.2–40.8% end-to-end**, `0–91` budget skips, **86.7–100.0%
  precision**, `0–3` distinct wrong pairs) vs **0.0% end-to-end** on exact-only,
  which never attempts a semantic lookup; exact-only reaches **66.8–83.1%**
  overall via repeats, and at 80% share (`0` budget skips) semantic reaches
  **91.1% vs 83.1%** (`6.61 s` vs `7.46 s` wall).
- Upstream latency curve at 200/800/2000 ms (80% repeat share): wall-time gain
  **4.5× / 4.1× / 6.0×** (`30.31 → 6.77 s`, `49.13 → 12.04 s`,
  `87.44 → 14.67 s`); mean end-to-end `2725.4 → 405.8 ms` at 2 s upstream.
- Semantic-lookup budget sweep (250/500/1000 ms, ConfigMap-verified per point,
  clean flushes, 20% share): **250 → 500 → 1000 ms** cuts budget skips
  **134 → 8 → 0**, raises first-sight paraphrase hits **12.5% → 37.5% → 40.8%**
  (`46.9% / 40.2% / 40.8%` attempted recall), lifts overall hit rate
  **79.8% → 89.8% → 90.0%**, and cuts wall time **10.25 s → 8.55 s → 7.92 s**.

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
- Load generator runs in-cluster; report generated from artifacts, with
  min/median/max across 3 shuffled repetitions.

## Do not say

- "95% cache hit rate" — false.
- "43–54% of unseen paraphrases" — retracted. The old EKS figure mixed
  first-sight requests with later repeats; the three-class, flush-verified
  re-measurement replaced it.
- "250 ms halves the hit rate" — retracted. Every artifact in that sweep
  recorded a live budget of 500 ms.
- "The cache always wins" — cold starts are slower than no cache.
- "100% upstream calls eliminated" without "100%-repeat workload".
- "$X saved" — the dollar column is modelled against a free mock. Say
  "upstream calls avoided".
- Any single-run number without its range. The warm arm spans 29.4–54.4%.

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
