# LLM Inference Gateway

[![CI](https://github.com/theritikkk/llm-inference-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/theritikkk/llm-inference-gateway/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE) [![Docs: CC BY 4.0](https://img.shields.io/badge/docs-CC%20BY%204.0-lightgrey.svg)](LICENSE-docs.md)

An OpenAI-compatible streaming gateway in front of two model backends, with a
measured semantic cache, per-tenant token buckets, circuit breaking, and
Prometheus metrics. Built to be read, not just demoed: the failure contract,
the cache threshold tradeoff, and the benchmark methodology are all in the
repo.

**This is the serving layer around the model** — routing, streaming, caching,
backpressure, and failure handling. It is not a chatbot and it is not a
LiteLLM wrapper.

```
                ┌──────────────────────────────────────────────┐
   client ────▶ │  FastAPI  /v1/chat/completions  (SSE | JSON) │
                └───────┬───────────────┬──────────────┬───────┘
                        │               │              │
                 token bucket     semantic cache    router
                 (Redis Lua,      (bge-small +      (health, circuit,
                  per-tenant)      cosine + guards,  admission, fallback)
                                   single-flight,          │
                                   exact fast path,        ├──▶ Ollama (local)
                                   alias pointers)         └──▶ OpenAI-compatible
                                                                (hosted / mock)
                                     │
                        embedding service (optional, own process / HPA)
```

Scale-out (embedding service, multi-instance, calibration, k8s):
[`docs/SCALE.md`](docs/SCALE.md).

---

## What it actually does

| Capability | Implementation |
|---|---|
| OpenAI-compatible API | `POST /v1/chat/completions`, SSE or JSON, `data: [DONE]` |
| Two backends | Ollama NDJSON and OpenAI SSE, normalized to one event shape |
| Failover | Priority list, health-cached, **only before the first token** |
| Circuit breaker | Consecutive-failure, half-open probe, capped exponential backoff |
| Admission | Per-backend concurrency: `spill` to the next backend or `queue` |
| Semantic cache | FastEmbed `BAAI/bge-small-en-v1.5` (384d) + Redis bounded index |
| Cache safety | Numeric / negation / antonym guards; temperature ≤ 0.3; single-turn; no tools |
| Exact fast path | SHA-256 of (namespace, prompt) → skip embedding on repeats |
| Alias pointers | Confirmed paraphrase → query-id → source entry (never a second answer) |
| Single-flight | Redis `SET NX PX` + poll; keyed on nearest neighbor when close |
| Rate limits | Two-dimensional Redis Lua token bucket (requests + tokens), fail-open |
| Observability | Prometheus TTFT p50/p95, tokens, cache events, upstream errors, inflight |
| Admin | `/admin/stats`, `/admin/config`, cache lookup, flush, live dashboard |
| Auth | Bearer API keys → tenant; constant-time compare; admin token |
| Chaos testing | Mock upstreams with stall / truncate / 5xx / down, for reproducible load |

---

## Quick start

```bash
# 1. Redis (any 5.x+; the repo uses 7.4 on a non-default port in dev)
docker run -d --name gw-redis -p 127.0.0.1:6379:6379 redis:7-alpine
# or: make redis  (uses 6390 so it does not fight an existing Redis)

# 2. Python (locked deps via uv; `pip install -e '.[embeddings,dev]'` also works)
uv sync --extra embeddings --extra dev && source .venv/bin/activate
# optional: --extra fast-json adds orjson (faster streaming; see src/gateway/jsonutil.py for its open advisories)

# 3. Backends — either real Ollama or the chaos mock
ollama pull qwen2.5:0.5b
# optional second backend: set GATEWAY_API_KEYS / config/backends json

# 4. Run
cp .env.example .env
uvicorn gateway.asgi:app --app-dir src --port 8080
```

Check it:

```bash
curl -s localhost:8080/readyz | jq
curl -s localhost:8080/v1/models -H 'authorization: Bearer sk-dev-acme' | jq
```

### Observability UI

![Admin sign-in](docs/screenshots/admin-login.jpeg)

The dashboard is behind a session cookie; the token is never in the URL.
Once signed in, the live view shows TTFT split by cache hit/miss, hit rate,
throughput, queue depth, backend health, and recent request metadata (never
prompt text):

![Live dashboard](docs/screenshots/dashboard.jpeg)

These two images were captured from the deployed EKS stack *after* the auth fix.
The older `screenshots/` directory is a raw capture from before that fix — it
shows the token in the URL and pre-fix numbers. It is not linked directly; the
representative frames are cropped and annotated in
[`docs/EVOLUTION.md`](docs/EVOLUTION.md), which tells the story of what changed.

### Security defaults

- **Redis is bound to loopback** in the quick start. Never publish 6379 on
  `0.0.0.0` without a password.
- **Set `GATEWAY_ADMIN_TOKEN`** to a real secret. The default is
  `dev-admin-token` and it is printed in every example in this repo.
- **The dashboard cookie is a random session id**, not the admin token.
  `POST /admin/login` is throttled per client IP (5 attempts/minute) and sets
  an HttpOnly, SameSite=Strict cookie (Secure when served over HTTPS).
  `X-Forwarded-For` is ignored unless the socket peer is listed in
  `GATEWAY_TRUSTED_PROXIES`, so a caller cannot rotate that header to dodge
  the throttle.
  `POST /admin/logout` revokes the session.
- **Do not expose `/dashboard` publicly.** It is an internal tool. The EKS test
  restricts its NodePort to a single source IP; do the same or use
  `kubectl port-forward`.
- Rotate `GATEWAY_API_KEYS` before sharing a deployment. The example key in
  this repo is public and must not be used anywhere real.

### Stream a completion

```bash
curl -N localhost:8080/v1/chat/completions \
  -H 'authorization: Bearer sk-dev-acme' \
  -H 'content-type: application/json' \
  -d '{
    "model": "local",
    "stream": true,
    "temperature": 0,
    "max_tokens": 64,
    "messages": [{"role": "user", "content": "Explain token bucket rate limiting."}]
  }'
```

Response headers you will actually use:

- `x-gateway-cache: hit | miss | bypass | disabled`
- `x-gateway-cache-reason: exact | alias | empty | below_threshold | numeric_mismatch | …`
- `x-gateway-cache-similarity: 0.9134`
- `x-gateway-backend: local-sim`
- `x-request-id`

### Prove the cache

```bash
# miss
curl -is localhost:8080/v1/chat/completions \
  -H 'authorization: Bearer sk-dev-acme' -H 'content-type: application/json' \
  -d '{"model":"local","stream":true,"temperature":0,
       "messages":[{"role":"user","content":"Explain how mmap works."}]}' \
  | grep -i x-gateway-cache

# paraphrase → hit
curl -is localhost:8080/v1/chat/completions \
  -H 'authorization: Bearer sk-dev-acme' -H 'content-type: application/json' \
  -d '{"model":"local","stream":true,"temperature":0,
       "messages":[{"role":"user","content":"Give me a simple explanation of mmap."}]}' \
  | grep -i x-gateway-cache
```

### Bypass the cache (A/B)

Send `x-gateway-cache-bypass: 1`. The gateway neither looks up nor stores.
That is how the benchmark's `cache_off` arm works.

---

## The number that matters

Two environments, never mixed. Full tables, spread, and method:
[`docs/RESULTS.md`](docs/RESULTS.md). How the system got there, with the
annotated dashboard captures: [`docs/EVOLUTION.md`](docs/EVOLUTION.md).

### Laptop (8-core arm64, in-process FastEmbed, local Redis)

160 prompts, 50 concurrent, mock upstream, threshold 0.84, median of 3 runs.

| workload | hit rate | hit precision | p50 TTFT | p95 TTFT | upstream | wrong |
|---|---:|---:|---:|---:|---:|---:|
| cache off | 0% | — | 252 ms | 334 ms | 160 | 0 |
| cold cache | 18.8% | 97.5% | 485 ms | 855 ms | 130 | 4 |
| 40 canonicals pre-warmed | 53.1% | 97.5% | 438 ms | 782 ms | 75 | 3 |
| repeat traffic (hot cache) | 100% | 98.1% | 47 ms | 80 ms | 0 | 3 |

**Unseen paraphrases are 37–38% of the 120, at ~98% paraphrase-only precision**
(`bench/results/calibration.md`). The 53% above is the *overall* warm hit rate
and includes 40 prompts the cache has already seen. Do not swap them.

### EKS (3× t4g.small: 2 service nodes + 1 auxiliary, gateway 2 replicas, embedding 2 replicas)

Three-arm repeat-share sweep (25 concurrent, 800 requests/arm, mock upstream,
threshold 0.84, 500 ms lookup budget, generation-fenced flushes verified at
`entries_after_flush = 0` before every arm). Authoritative tables:
[`bench/results/eks/eks_experiment.md`](bench/results/eks/eks_experiment.md)
and [`docs/RESULTS.md`](docs/RESULTS.md).

- **Repeat traffic vs cache-off** (160 prompts, 3 shuffled reps): **100% hit**,
  TTFT p50 **41.2 ms** / p95 **90.1 ms** (vs **136.5 / 207.6 ms**), **0**
  upstream calls, **8.9× faster wall clock** (`0.67 s` vs `5.90 s`). Cold starts
  are slower than cache-off (`489.1 ms` vs `136.5 ms` p50; `7.40 s` vs
  `5.90 s` wall).
- **Three-class repeat-share sweep (bypass vs exact-only vs semantic, 20–80%
  share):** exact-only reaches **73.0% / 77.8% / 83.2%** overall via repeats
  (**0%** first-sight paraphrase hit by construction). Semantic reaches
  **82.8% / 86.6% / 88.8%**, a **+9.8 / +8.9 / +5.5** point gap, with
  **18.3% / 30.8% / 30.0%** end-to-end `first_sight_paraphrase` hit
  (**39.3% / 43.5% / 39.1% first-sight attempted recall**; `64 / 35 / 28`
  first-sight lookups hit the 500 ms budget). Semantic also lifts
  repeat-paraphrase hit to **92.3% / 91.4% / 85.0%** versus **81.5% / 79.3% /
  65.0%** exact-only. The wall-clock tradeoff is real: exact-only is faster at
  20% share (`10.03` vs `10.59 s`), semantic is faster at 50% (`8.53` vs
  `8.89 s`), and exact-only is marginally faster at 80% (`7.42` vs `7.56 s`).
- **Upstream latency curve** (80% share, 200 / 800 / 2000 ms upstream TTFT):
  **4.2× / 6.0× / 7.3×** faster wall clock (`87.25 s → 11.99 s` and mean e2e
  `2719.2 → 316.8 ms` at 2 s upstream).
- **Semantic-lookup budget** (250/500/1000 ms, ConfigMap-verified per point):
  skips **232 → 40 → 0**, overall hit **67.9% → 86.9% → 90.4%**, first-sight
  end-to-end **7.5% → 28.3% → 40.8%**, wall **13.38 → 8.97 → 8.76 s**.
- The laptop table above and calibration numbers live independently and do not
  depend on the EKS flush path. The earlier 2026-11-22 repeat-share (`43–54%`)
  and 500 ms-stale budget artifacts are withdrawn. They are kept out of the
  repository (under the gitignored `bench/results/archive/`) and are not used
  for any number here.

Read the rows honestly:

- **The overall hit rate is dominated by exact/alias matches** on prompts the
  cache has already seen (`90.6–94.1%` of all hits across the 20–80% shares). Only
  the `first_sight_paraphrase` class measures semantic recall.
- **The warm 160-prompt burst is only 3% faster than cache-off** (`5.71` vs
  `5.90 s`) because 40–74 of its 120 first-sight lookups hit the 500 ms budget.
  The repeat-share sweep is the cleaner semantic result because repeats pace
  the first-sight arrivals.
- **An earlier 50-concurrent run showed the cache losing on repeat traffic.**
  That was a configuration bug (the budget wrapped exact hits; skipped misses
  were never stored), now fixed and documented in `docs/RESULTS.md`.
- **Wrong-group hits are errors and are reported**: 1.2%–3.1% on deliberate
  hard negatives (`0–3` distinct wrong pairs per share). Aliases preserve the
  original similarity, expire in 900 s, and can be deleted.

Reproduce:

```bash
make stack && make bench     # laptop, 3 reps
make calibrate               # paraphrase-only precision, tuning + holdout
```

## Failure semantics

These are the questions this project exists to let you answer.

**Upstream dies after the first token?**
Headers are already on the wire; the status code cannot change. The gateway
emits `event: error` with a namespaced payload, then `data: [DONE]`, and
closes. The client must treat a stream without `finish_reason: "stop"` as
truncated. Failover is impossible at this point — splicing a second backend's
tokens onto the first would corrupt the completion. Truncated streams are
**not** written to the cache.

**Upstream dies before the first token?**
The router tries the next healthy backend (circuit closed, admission slot
free). If none remain, the client gets `503 no_backend_available`. HTTP 200
is only committed after a meaningful first token or a cache hit.

**Redis dies?**
Two independent degradations. Cache: lookups fail open to a miss; every
request goes upstream; correctness is preserved. Rate limiter: fails open by
default (`GATEWAY_RATELIMIT_FAIL_OPEN=1`) so a Redis outage does not become a
new outage domain; set it to `0` to fail closed. Single-flight falls back to
the in-process `MemoryFlight`. The gateway stays up.
If Redis is down when the gateway *starts*, it serves from the in-process
store, flight and limiter and retries Redis in the background (1 s doubling to
30 s); once Redis answers, all three switch over. Set
`GATEWAY_REDIS_REQUIRED_FOR_READY=1` (the k8s manifests do) to keep `/readyz`
failing until then, so a replica never takes traffic with per-pod limits.

**Semantic cache returns a wrong answer?**
Real risk, especially on hard negatives (p95/p99, 429/503, enable/disable,
token/leaky bucket). Mitigations, in order: cosine threshold, numeric
signature guard, negation guard, antonym guard, tenant-scoped namespaces,
temperature ≤ 0.3, single-turn only, no tools, no multimodal. Even then, a
bi-encoder will sometimes score a wrong pair above the threshold. Those hits
are measured end-to-end and reported, not relabeled. Aliases are pointers, so
a stored canonical answer can never be shadowed by a later paraphrase match.

**Cache stampede on a cold popular prompt?**
Single-flight. The first request is the leader; the rest wait on the cache
with a hard deadline. The flight key is the nearest cached neighbor when one
is within `singleflight_window` of the threshold, so paraphrases coalesce too,
not just byte-identical prompts. If the leader dies, the lock TTL expires and
exactly one waiter takes over.

**Client disconnects mid-stream?**
The generator is cancelled; finalize is shielded so the cache write and
accounting still happen (or are skipped, for a truncated stream). The upstream
handle is closed and the admission slot is released.

---

## Why not LiteLLM?

LiteLLM is production-grade and I would use it at a company that needs 100+
provider adapters tomorrow. It already ships a semantic cache with a
configurable similarity threshold, per-key/team budgets, and router fallbacks
with cooldowns. I am not claiming those features are missing.

What I actually did differently, and can defend with artifacts in this repo:

1. I built the cache and **measured its failure modes** on an adversarial
   corpus: paraphrase-only precision, wrong-answer rate, and a fresh holdout
   set the guards were not tuned on. See `docs/BENCHMARK.md`.
2. I own the mid-stream error contract end to end (`event: error`, no silent
   splice, truncated streams never cached) and test it.
3. Single-flight keyed on the nearest cached neighbour, so paraphrases
   coalesce and not just byte-identical prompts.
4. A semantic-lookup **time budget** so a slow embedder cannot make a cold
   start worse than no cache at all.
5. A benchmark that reports wrong hits as errors and publishes the spread.

So: LiteLLM provides these generically; I built and measured my own to
understand the tradeoffs. Using it would have been the right *ops* decision
and the wrong *learning* decision. This project is the latter.

---

## Design decisions

**Why normalize to OpenAI's schema?** Every client library already speaks it.
Ollama's native API and OpenAI's differ in streaming framing and usage
reporting; normalizing at the edge means `stream`, `usage`, and error shapes
behave the same regardless of backend.

**Why a bounded brute-force vector index on vanilla Redis?** At ≤ 2k entries ×
384 dims, a NumPy dot product over a ZSET-backed hash is sub-millisecond. The
store interface (`candidates` / `get_many` / `put`) is the seam where
RediSearch KNN or pgvector slots in at 100k entries. I did not want a vector
database to be a requirement for a laptop demo.

**Why FastEmbed and not Ollama embeddings?** Measured on this machine:
`nomic-embed-text` via Ollama is 30–1700 ms per batch; FastEmbed BGE-small is
~6 ms single / ~24 ms at batch 6. MiniLM is faster but separates the hard
negatives worse. Parallel FastEmbed workers made it slower (ONNX already uses
the cores). This is a measured bottleneck, documented in `docs/DESIGN.md`.

**Why fail-open on Redis?** A cache outage should degrade latency, not
availability. A rate-limit outage should degrade global fairness, not
availability. Both are explicit choices.

**Why is the rate limiter a Lua script?** Read-modify-write across two keys
(`tokens`, `ts`) for two dimensions must be atomic. `INCR` counters cannot
express refill. One script, one round trip, no races.

**Why aliases are pointers, not copies?** A full second entry can shadow the
canonical answer for that exact prompt later. A pointer (`query-id → source-id`)
cannot, because a primary stored prompt always wins. Aliases also expire sooner
than the entry they point at, and there is a delete endpoint, because a wrong
hit that becomes an alias turns a one-time error into a persistent one. Full
reasoning: [`docs/DESIGN.md`](docs/DESIGN.md#aliases-are-pointers).

**Why a lookup time budget?** The embedder is the slow part of a cold start. If
a lookup takes longer than `GATEWAY_CACHE_LOOKUP_BUDGET_MS` (default 500 ms), the
request skips the cache and goes upstream. Without it, a saturated embedder
makes a cold start *worse* than no cache. A skipped lookup is still stored from a
bounded background queue, so the cache warms. If that queue is full, or the
embedder fails, the answer is stored without a vector: an exact repeat of the
prompt is still a hit, and only paraphrase matching is lost for that entry (an
embedder failure is reported as `miss`, reason `embedding_error`, not `bypass`). In the ConfigMap-verified sweep at
20% repeat share, `250 / 500 / 1000 ms` yielded `232 / 40 / 0` budget skips and
`7.5% / 28.3% / 40.8%` first-sight paraphrase hits (`90.4%` overall at `1000 ms`).
See [`docs/RESULTS.md`](docs/RESULTS.md).

**Why separate Redis for cache?** Cache keys are evictable; rate-limit counters
and single-flight locks are not. Under `allkeys-lru` on a shared instance, an
eviction can drop limiter state. `GATEWAY_REDIS_CACHE_URL` puts cache entries on
their own instance; the coordination instance runs `noeviction`.

**Why only cache temperature ≤ 0.3, single-turn, no tools?** A cached answer
to a sampling-heavy or tool-calling request is the wrong product. The gateway
is conservative: a miss costs latency, a wrong hit costs correctness.

---

## Layout

```
src/gateway/
  main.py            FastAPI routes, lifespan, admin
  pipeline.py        cache → single-flight → router → SSE
  router.py          admission, health, failover, StreamHandle
  circuit.py         consecutive-failure breaker
  ratelimit.py       Redis Lua + memory fallback
  auth.py            API keys → tenants
  cache/
    semantic.py      lookup / store / alias / guards
    store.py         Redis bounded index + memory store
    embedding.py     FastEmbed / Ollama / hashing + micro-batcher
    flight.py        Redis SET NX + memory single-flight
    text.py          normalize, numeric/negation/antonym guards
  upstream/          Ollama NDJSON and OpenAI SSE adapters
  web/dashboard.html
bench/
  corpus.py          40 adversarial topic groups
  load.py            aiohttp + uvloop SSE client
  run_experiment.py  cache_off / cold / warm / repeat, median of N
  threshold_sweep.py recall vs collision
  mock_upstream.py   OpenAI SSE + Ollama NDJSON + chaos
  eks_load.py        EKS suite/share/latency phases, writes JSONL artifacts
  eks_report.py      EKS report built from artifacts only
tests/               360 tests; Redis-backed ones run when Redis is on 6390 (CI provides it)
services/embedding/  standalone embedder (own queue, metrics, Dockerfile)
docs/                RESULTS, DESIGN, BENCHMARK, SCALE, RESUME
scripts/demo.sh      90-second curl walkthrough
scripts/smoke.sh     end-to-end assertions (CI runs it with real FastEmbed + Redis)
```

---

## Running it for real

```bash
make help
make stack        # redis:6390 + mock:9101 + mock:9102 + gateway:8080
make test         # pytest
make bench        # 3-rep experiment
make sweep        # threshold sweep
make demo         # 90-second curl walkthrough
```

Local simulation (no GPU, no API key):

```bash
GATEWAY_BACKENDS_FILE=config/bench.json \
GATEWAY_REDIS_URL=redis://127.0.0.1:6390/0 \
GATEWAY_EMBEDDING_PROVIDER=fastembed \
GATEWAY_CACHE_THRESHOLD=0.84 \
GATEWAY_EMBED_BATCH_MAX=6 \
GATEWAY_EMBED_BATCH_WINDOW_MS=4 \
uvicorn gateway.asgi:app --app-dir src --port 8080
```

Ollama backend: `config/ollama.json`.

Docker: `docker compose up --build` (Redis + embedding + gateway; Ollama stays on the host
via `host.docker.internal`).

## AWS EKS (test)

Credentials come from `~/.aws` (region `ap-south-1`). Cluster `llm-gw-test`,
**3× t4g.small** (Graviton, 2 vCPU each): two service nodes plus one auxiliary
node.

```bash
make aws-up        # eksctl create cluster (~15–20 min, billed)
make aws-deploy    # buildx arm64 → ECR → kubectl apply
kubectl -n llm-gateway get svc   # NodePort, not a LoadBalancer
make aws-down      # FORCE=1 make aws-down to skip the prompt
```

**What actually ran**, as opposed to what the manifests describe:

- gateway **2 replicas**, embedding **2 replicas**, HPAs pinned to 2/2 for the
  run; gateway and embedding have pod anti-affinity so each service node runs
  one of each
- `redis` (`noeviction`, limiter + flight locks) and `redis-cache`
  (`allkeys-lru`, cache entries only)
- **NodePort**, because this AWS account cannot create ELBs
  (`OperationNotPermitted`). The `LoadBalancer` path is untested.
- The load generator, mock upstream, and both Redis instances run on the
  dedicated `ng-aux` node (`deploy/eksctl-aux.yaml`), so the two service nodes
  run only gateway and embedding. Per-pod peak CPU is reported with the results,
  from a separate 1-rep probe of the same suite.
- `deploy/k8s/03-gateway.yaml` and `deploy/k8s/02-embedding.yaml` pin both HPAs
  to 2/2; raise `maxReplicas` to scale.

Cost: control plane ≈ $0.10/hr, each `t4g.small` ≈ $0.02–0.03/hr, so on the
order of **$0.22–0.26/hr** before data transfer. No load balancer, no NAT
gateway. Delete it when done.

---

## Known limitations

- Cache lookup is O(candidates) per request on the Redis ZSET. Fine at 2k,
  wrong at 100k — swap the store, keep the pipeline.
- **A wrong semantic hit can become a persistent alias.** Aliases are pointers
  with a shorter TTL (`GATEWAY_CACHE_ALIAS_TTL_S`, default 900 s) and there is
  `POST /admin/cache/alias/delete` to remove one, but a wrong hit that is
  aliased is served as a fast exact-looking hit until it expires or is deleted.
- **Global cache scope leaks timing and similarity.** With
  `GATEWAY_CACHE_SCOPE=global`, hit/miss and the similarity header let one
  tenant probe what another asked. The header is suppressed in global mode,
  but timing remains; keep tenant scope unless you control every caller.
- Metrics are process-local; multiple replicas need Prometheus to aggregate.
  Per-process `/admin/stats` is not a cluster-wide number.
- The load balancer in the EKS test is a NodePort. This AWS account cannot
  create ELBs, so the manifests' `LoadBalancer` path is untested.
- The benchmark uses a chaos mock for reproducibility. Absolute latency is a
  lab number; the ratios are the result.
- Redis is a single pod per role. Hash-tags keep a namespace on one slot if you
  add a cluster later.
- The spend cap is in-process and coarse (paid calls per minute per tenant).
  It survives a Redis outage but does not aggregate across replicas.

## If this had to serve 10×

1. RediSearch KNN or pgvector behind the existing `store` interface.
2. More embedding replicas (or a GPU) — the embedding service exists, but on
   two 2-vCPU nodes it is still the cold-start bottleneck.
3. Per-tenant cost attribution and a cluster-wide budget, not a per-process cap.
4. Multi-region: cache is already tenant-scoped; the router needs a region
   preference.
5. Horizontal scale behind a real load balancer; Redis becomes the
   coordination point.

---

## Interview short answers

**LiteLLM vs this?** See [Why not LiteLLM?](#why-not-litellm).

**Upstream dies after headers?** `event: error` + `[DONE]`. No splice. No
cache write. Status stays 200 because it already left.

**False-positive cache hit?** Guards + threshold + end-to-end attribution.
A wrong hit is an error in the report. Aliases preserve the original
similarity so a locked-in miss does not masquerade as an exact match.

**Stampede?** Single-flight on nearest-neighbor keys, Redis `SET NX PX`,
leader crash → TTL takeover, not a herd.

---

*Ritik Raj — serving layer around small models, measured honestly.*

## Licence and credit

Created by **Ritik Raj** ([@theritikkk](https://github.com/theritikkk)).

- **Code:** [Apache License 2.0](LICENSE). Use it, change it, sell it, but keep the [`NOTICE`](NOTICE)
  file and say what you changed.
- **Docs, write-ups and findings:** [CC BY 4.0](LICENSE-docs.md). Share and adapt them with credit.
- **Citing:** use GitHub's "Cite this repository" button ([`CITATION.cff`](CITATION.cff)).

Versions published before 2026-12-31 were released under the MIT licence and stay available under it.
