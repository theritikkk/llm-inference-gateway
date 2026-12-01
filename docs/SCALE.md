# Scale-out notes

What is actually built, what was actually run, and what is still a manifest.

## 1. Distributed embedding service — built and run

`services/embedding/` is a real process: bounded queue, windowed micro-batches,
its own Prometheus metrics (`embedding_queue_seconds`, `embedding_infer_seconds`,
`embedding_batch_size`, `embedding_requests_total`), and a Dockerfile.

The gateway talks to it with `GATEWAY_EMBEDDING_URL`. The model id is identical
to the in-process provider, so moving embeddings out of process does not
partition the cache. If the service is down at boot, the gateway falls back to
in-process FastEmbed; if it fails at runtime, the cache bypasses and traffic
still goes upstream.

**Measured on this laptop** (HTTP to 127.0.0.1:8100):

| concurrency | batch | p50 | p95 | texts/s |
|---:|---:|---:|---:|---:|
| 1 | 1 | 11 ms | 24 ms | 64 |
| 16 | 1 | 90 ms | 131 ms | 120 |
| 16 | 6 | 332 ms | 642 ms | 153 |
| 32 | 1 | 416 ms | 847 ms | 46 |

**Measured on EKS** (2 replicas, 2 vCPU nodes). In the older co-located topology
the embedder did hit its CPU limit (`854–999 m` of `1000 m`) and semantic lookups
at 50 concurrency mostly exceeded the budget. After moving the generator, mock
upstream, and Redis to a dedicated node and running at 25 concurrency, the
embedder peaks at `387 m / 1000 m` and the gateway at `252 m / 500 m`. The
remaining limit is the single inference worker and burst arrival, not CPU. See
`docs/RESULTS.md` §6.

## 2. Multi-instance gateway — built and run

Redis is the coordination point for cache, rate limit and single-flight.

`bench/multi_instance.py` starts two replicas and checks:

| check | result |
|---|---|
| write on A, read on B | miss → hit |
| 24 identical prompts across 2 instances | 23 hits, 1 miss, **1 upstream call** |
| global token bucket, burst 8, 20 sends | **8 allowed, 12× 429** |

Two Redis instances are now used in the EKS manifests: `redis-cache`
(`allkeys-lru`, cache entries only) and `redis` (`noeviction`, limiter counters
and flight locks). Sharing one instance under LRU could evict limiter state.

`/admin/stats` is per-process. Prometheus aggregates; the dashboard uses
ClientIP session affinity so its numbers come from one replica.

## 3. Cache evaluation — built and run

`bench/evaluate_cache.py` reports **paraphrase-only** precision (canonicals
excluded) with and without guards, on the tuning corpus and on a fresh
15-group holdout (`bench/holdout.py`).

Headline at 0.84: precision 97.9% / recall 38.3% (tuning, no guards);
100% precision on holdout. Guards cost recall and add no precision at 0.84 on
holdout. AUROC 0.807 (tuning) / 0.891 (holdout).

The guards were designed against the tuning corpus's collisions, so that row is
an upper bound. The holdout row is the honest check, and it is small (45
paraphrases). A real deployment needs per-tenant calibration and sampled human
review.

## 4. Observability — built

Gateway metrics added: `gateway_embedding_queue_depth`,
`gateway_embedding_errors_total`, `gateway_cache_lookup_budget_exceeded_total`,
`gateway_hosted_cap_rejections_total`,
`gateway_cost_usd_total{tenant,model,direction}`.

`/admin/stats` adds `tokens_per_sec`, `cost_usd`, `embedding_queue_depth`.
The dashboard shows throughput, spend, queue depth and per-backend state.

### Dashboard authentication

- `POST /admin/login` verifies the admin token and returns a **random session
  id** in an HttpOnly, SameSite=Strict cookie. The cookie never contains the
  token.
- Sessions live in Redis (`gw:session:<id>`, 8 h TTL) so any replica accepts
  them; in-process fallback when Redis is unavailable.
- Login is throttled per client IP (5 attempts / 60 s) and returns 429 with
  `retry-after`.
- `POST /admin/logout` revokes the session.
- The cookie is `Secure` when the request arrives over HTTPS. Over plain HTTP it
  cannot be, which is one more reason to terminate TLS in front of it.

### Network exposure in the test

The EKS NodePorts are restricted to a single source IP (`/32`) in the node
security group. The admin token and the tenant API key were rotated from the
repo defaults before the final run. Neither value is in this repository.

### Alerts

`deploy/k8s/09-alerts.yaml` covers the silent failures: coordination Redis
above 85% of `maxmemory` (it runs `noeviction`, so a full instance starts
rejecting limiter writes), no cache writes for 15 minutes, a saturated
embedding queue, and paid-cap rejections.

## 5. Kubernetes — manifests plus one real run

`deploy/k8s/` deploys: namespace/config/secret, `redis` (noeviction),
`redis-cache` (allkeys-lru), `mock-local`, `embedding` (HPA 2–4), `gateway`
(HPA 2–6, PDB), `bench`, and NodePort services for the API, the load-test
entrypoint, and mock admin.

What was actually run on `llm-gw-test`:

- 3× `t4g.small` nodes: two service nodes run gateway 2 replicas + embedding
  2 replicas (pinned for the run so an autoscaler could not react mid-test),
  and a dedicated `ng-aux` node runs the generator, mock upstream, and both
  Redis instances
- NodePort services. **This AWS account cannot create ELBs** (`OperationNotPermitted`),
  so the `LoadBalancer` path in the manifests is untested.
- Peak CPU per pod is reported from a separate 1-rep probe; neither service is
  CPU-saturated on the isolated topology.

Cost: the EKS control plane is roughly $0.10/hr and each `t4g.small` is roughly
$0.02–0.03/hr on-demand, so this test stack is on the order of **$0.22–0.26/hr**
before data transfer. There is no load balancer or NAT gateway in this setup.

## 6. Known gaps

- No cluster-wide budget: the paid-call ceiling is per process.
- No per-tenant cost attribution beyond a modelled counter.
- Embedding *serialisation* and burst arrival are the binding constraint, not
  CPU: one inference worker per pod with an 8-text / 4 ms batch window. More
  replicas, a second worker, or a GPU is the next change, not a threshold tweak.
- The alias TTL bounds the lifetime of a wrong hit, but a wrong hit is still
  served fast until it expires or is deleted.
