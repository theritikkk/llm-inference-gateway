# Design

This is the document for the decisions that do not fit in a README table.

## Request lifecycle

```
POST /v1/chat/completions
  │
  ├─ auth: Bearer key → tenant (constant-time compare)
  ├─ rate limit: reserve 1 request + estimated prompt tokens (Redis Lua)
  │
  ├─ cache eligible?
  │    temperature ≤ 0.3, n=1, no tools, single-turn, no images,
  │    prompt ≥ 8 chars, no x-gateway-cache-bypass
  │
  ├─ lookup
  │    1. exact: sha256(namespace, prompt) → doc     (no embedding)
  │    2. alias: query-id → source-id → doc          (no embedding)
  │    3. semantic: embed → ZSET candidates → cosine
  │         ├─ below threshold → miss
  │         ├─ numeric / negation / antonym guard → miss
  │         └─ pass → hit
  │
  ├─ miss → single-flight join
  │    key = nearest-neighbor id if sim ≥ threshold - 0.03
  │         else sha256(prompt)
  │    Redis SET NX PX; followers poll the cache
  │
  ├─ still miss → router.open()
  │    phase 1: spill across healthy, non-saturated backends
  │    phase 2: queue on the best remaining backend
  │    first meaningful token commits the handle
  │    (HTTP 200 is now on the wire)
  │
  └─ stream
       cache hit  → replay in 32-char chunks, usage from the entry
       upstream   → normalized events, usage settled after last token
       error      → event: error + [DONE]; no cache write
       finalize   → store (miss only), release flight, settle tokens,
                    observe TTFT — all BEFORE the [DONE] sentinel
```

The `namespace` is `v1 | embedder-id | model | tenant | system-fingerprint`.
A 2k-token system prompt never enters the embedding; it only changes the
namespace. Tenant scoping is the default (`GATEWAY_CACHE_SCOPE=tenant`);
`global` is an explicit opt-in for a shared cache.

## Why the cache is conservative

A wrong hit is worse than a miss. The guards exist because embedding
similarity is weakest exactly where production traffic is nastiest:

| Guard | Catches | Example |
|---|---|---|
| numeric signature | p95 vs p99, 429 vs 503, 12.5% vs 25% | "alert on p95" vs "alert on p99" |
| negation | enable vs do-not-enable | "cache this" vs "do not cache this" |
| antonym | enable/disable, allow/block, read/write | "enable persistence" vs "disable persistence" |

These are cheap (regex on the already-normalized prompt) and they block the
collisions the sweep actually produced. They also cause some false rejects —
that is the point. A miss costs one upstream call. A wrong hit costs a wrong
answer served with a 200.

Additional eligibility rules are product decisions, not model decisions:
sampling-heavy requests, tool calls, and multi-turn conversations are not
cached. The cache is a single-turn FAQ accelerator, not a conversation memory.

## Aliases are pointers

First implementation stored a full `CacheEntry` copy under the query hash.
That allowed this sequence:

1. `g01-c` (token bucket canonical) is a miss and is stored.
2. Later, a `g02` paraphrase hits `g01` at 0.887 and is aliased — fine.
3. Worse: `g01-c` itself semantically hits `g02-c` during a concurrent warmup
   (never stored as a primary), is aliased to `g02`'s answer, and the next
   `g01-c` is an "exact" hit at similarity 1.0 serving the wrong topic.

The fix: an alias is `query-id → (source-id, original_similarity)`. Lookup
order is **primary, alias, semantic**. `store()` of a miss always writes a
primary and therefore wins. The original similarity is preserved in the
header, so a locked-in miss does not masquerade as an exact match.

## Single-flight

A cold popular prompt with 50 concurrent copies should produce **one**
upstream call. The leader holds a Redis lock (`SET NX PX`); followers poll
the cache every 30 ms. The interesting part is the key:

- byte-identical prompts: `sha256(prompt)`
- near-neighbors: `near:{nearest_id}` when `sim ≥ threshold - 0.03`

Without the near-neighbor key, three paraphrases of the same intent that all
miss (or all hit the same empty namespace) would stampede. With it, they
coalesce. The recheck after acquiring the lock is a full `lookup_vector`, so
a follower can pick up a store that landed while it waited.

If the leader crashes, the lock TTL expires and exactly one waiter wins the
`SET NX`. That is failover, not a herd.

## Circuit breaker

Consecutive failures, not a sliding error ratio. With long-lived streaming
requests a ratio over a handful of samples is noise. Half-open allows one
probe; a failed probe re-opens with doubled cooldown, capped at 120 s.

Failover happens **only** in `router.open()`, i.e. before the first token.
Once `StreamHandle` exists, the HTTP status is committed. That is the
invariant the whole pipeline is built around.

## Admission: spill vs queue

Each backend has `max_concurrency` and `admission`:

- `spill`: if full, try the next backend immediately; never wait. Used for
  the local model so a burst overflows onto the hosted API rather than
  queueing a laptop GPU.
- `queue`: wait for a slot in a FIFO queue. Used for the hosted API so we do
  not pay overage for traffic the local model could have absorbed.
  `max_queue` caps how many may wait (0 = unlimited) and `queue_timeout_s`
  (default 30) how long.

Rules (experiment 1, `experiments/overload_queue/`):

- A request first takes a free slot anywhere without waiting, then joins the
  queue of one `queue` backend, the one with the shortest expected wait. All
  waiting shares one deadline; it never waits out one timeout per backend.
- The queue is first-in first-out with direct hand-off: a freed slot goes to
  the oldest waiter, so a newcomer cannot overtake it.
- A request whose expected wait is longer than `max_wait_s` is refused at
  once (`wait_too_long`) instead of joining: it would finish after its client
  gave up, so serving it only costs a slot. Without `max_wait_s`, a request
  is refused when it is not expected to finish (wait + its own service time)
  within `queue_timeout_s` of arriving.
  Set `max_wait_s` to the clients' deadline minus a normal request's duration.
- Before any request has completed, the expected wait uses
  `expected_service_s` (default queue_timeout_s / 10), raised to the age of the
  oldest running request; after that, the average of requests that ran to the
  end. Streams cut short by their client are not counted: under overload they
  would teach the gateway that requests are short.
- A backend that answers 429 or 503 is busy, not broken: one retry on the same
  slot after about 0.1 s, and it never counts against the circuit breaker
  (`backend_busy` if it is still busy). Connection errors, timeouts and other
  5xx still do.
- A full queue refuses at once: 503 `no_backend_available` with `Retry-After`
  and `x-gateway-refusal: queue_full | queue_timeout | wait_too_long | backend_busy | circuit_open | all_busy`,
  always before any byte of the stream. Tenant rate limits stay 429.
- Retry-After is the expected wait, (waiting + 1) x mean service time / slots,
  with the mean an EWMA of how long requests held a slot, stretched by a random
  0-25 % so refused clients do not all return in the same second.
- A waiting request is cancelled when its client disconnects
  (`GATEWAY_CANCEL_ON_DISCONNECT=1`, default), so no backend work starts for a
  client that has gone.
- The circuit-breaker permit is taken only once a slot is ours, so a waiter
  never holds a half-open probe.
- The upstream HTTP pool is sized to `max_concurrency` + 8; httpx's default of
  100 connections was a second, hidden queue above 100.

## Embedding on CPU

Measured on an 8-core arm64 laptop (the benchmark machine):

| provider | n=1 | n=6 | n=8 | n=32 |
|---|---|---|---|---|
| FastEmbed bge-small | ~6 ms | ~24 ms | 50–80 ms | 300+ ms |
| FastEmbed MiniLM | ~8 ms | — | ~40–80 ms | ~120–280 ms |
| Ollama nomic-embed | ~30 ms warm | — | ~320 ms | 1.3–1.7 s |

MiniLM is faster but, on this corpus, separates the hard negatives worse.
Parallel FastEmbed workers made throughput worse (ONNX already saturates the
cores). The gateway micro-batches (`GATEWAY_EMBED_BATCH_MAX=6`,
`GATEWAY_EMBED_BATCH_WINDOW_MS=4`) which is the sweet spot for 50 concurrent
lookups.

**This is the measured bottleneck on semantic hits.** Exact hits skip it
entirely. That is why the benchmark splits the hit path.

## What I would change next

1. Embedding sidecar (or GPU) — the first real-scale change.
2. RediSearch KNN behind `store.py`.
3. Per-tenant cost attribution.
4. A second-region read replica of the cache.

## What I deliberately did not build

- A vector database. The interface is the seam; the demo does not need it.
- Conversation memory. Single-turn only.
- Provider explosion (100 clouds). Two adapters, normalized.
- A fine-tuning / eval harness. Out of scope.

## Guards, honestly

The numeric / negation / antonym guards were designed after looking at the
tuning corpus's collisions, so their score there is in-sample. The holdout in
`bench/holdout.py` is the out-of-sample check.

Measured at threshold 0.84, paraphrase-only (`bench/results/calibration.md`):

| corpus | precision | recall | precision with guards | recall with guards |
|---|---:|---:|---:|---:|
| tuning | 97.9% | 38.3% | 97.8% | 36.7% |
| holdout | 100% | — | 100% | — |

The guards cost recall and add no precision at 0.84 on either set. At lower
thresholds (0.70) they buy ~2.5 pp of precision. They are kept because they
prevent specific classes of error (p95 vs p99, enable vs disable), not because
they lift the aggregate. A 40-group corpus and a 15-group holdout are both
small; per-tenant calibration and sampled review remain necessary.

## Lookup budget

`GATEWAY_CACHE_LOOKUP_BUDGET_MS` (default 500 ms) applies **only to the
embedding step**. Exact and alias lookups are plain Redis reads and are never
bounded: wrapping them in a timeout can abandon a guaranteed hit, which is
exactly what a first version did (an early EKS run lost hits on 100%-repeat
traffic because of it).

When the budget trips, the request is recorded as a **miss**, not a bypass, and
the response is written to a bounded background queue (`CacheWriter`, 2 workers,
256 slots) which computes the embedding and stores the entry. Without that, a
busy embedder means nothing is ever stored and the cache never warms — an early
EKS run observed a near-zero paraphrase hit rate for exactly this reason.

Measured budget sweep, the skip counters, and the effective budget per arm are
in `docs/RESULTS.md`. A tight budget bounds p50 but abandons lookups; a very
tight one stops the cache from warming at all. Choose it below your upstream
latency and above your embedder's p95.

## Alias TTL and deletion

An alias is a pointer with `GATEWAY_CACHE_ALIAS_TTL_S` (default 900 s), shorter
than the entry TTL. `POST /admin/cache/alias/delete` removes one. A wrong
semantic hit that gets aliased is still served fast until it expires or is
deleted; that is a deliberate tradeoff, documented in the limitations.

## Redis split

`GATEWAY_REDIS_URL` holds limiter counters and single-flight locks
(`noeviction`). `GATEWAY_REDIS_CACHE_URL` holds cache entries
(`allkeys-lru`). Sharing one instance under LRU can evict a limiter bucket or a
flight lock, which would silently remove a limit.

## Paid-call ceiling

`hosted_calls_per_min` per tenant is enforced **in-process**, deliberately not
in Redis. The distributed limiter fails open when Redis is unavailable, which is
exactly when an unbounded hosted bill could happen. The ceiling is coarse (per
process, per minute) and does not aggregate across replicas.

## Dashboard authentication

`POST /admin/login` exchanges the admin token for an HttpOnly, SameSite=Strict
cookie. The token is never accepted from a query string, because URLs end up in
history, proxy logs and screenshots. Unauthenticated `/dashboard` returns a
login page, and `/admin/*` requires either the header or the cookie.
