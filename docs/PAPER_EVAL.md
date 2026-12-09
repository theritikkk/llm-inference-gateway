# Research-grade evaluation

Harnesses live in `bench/paper/`, outputs in `bench/results/paper/<phase>/`.
Every run writes raw per-request (or per-pair) JSONL, a `summary.json`, and a
`meta.json` with the git commit (and whether the tree was dirty), the `uv.lock`
hash, the seed, hardware, OS, Python, the Redis server version and the digests
of any Ollama models involved. Install with `make install` (adds the `paper`
extra: scipy, datasets, schemathesis, mutmut).

Phases run one at a time: nothing that loads the CPU or GPU runs while another
phase is measuring.

| Phase | Command | What it measures |
|---|---|---|
| 1. Correctness | `make paper-fuzz`, `make paper-mutation` | schemathesis against the app's own OpenAPI schema (in-process fakes; any 5xx or schema violation is a finding); mutation score of `src/gateway/cache/` and `src/gateway/router.py` and the surviving mutants |
| 2–3. Cache safety, embedder sweep | `make paper-cache-safety` | PAWS (labeled_final) and QQP pairs through the real `SemanticCache`: similarity, guard verdict and gold label per pair; guards on vs off; thresholds 0.70–0.98, chosen on dev, reported on held-out test; AUROC, false-hit rate with Wilson CIs, McNemar for the guard ablation |
| 5. Models | `make paper-models` | the real-model benchmark (`scripts/real_bench.sh`) repeated 5× per model with seeded order and a fresh cache namespace per repetition; mean and bootstrap CI across repetitions |
| 6. Realistic traffic | `make paper-zipf` | k6 open-model arrivals with Zipf(s) prompt popularity, s ∈ {0.8, 1.0, 1.2}, over QQP questions; mock upstream calibrated to the measured gemma3:4b TTFT and decode speed; hit rate, TTFT and upstream calls saved per 1,000 requests |
| 7. Fault injection | `make paper-faults` | toxiproxy between the gateway and Redis, the embedder and both upstreams; Redis down / latency / resets, upstream stall / truncation / 5xx / resets, slow embedder, all backends down; the README failure contract checked at the client, availability and recovery time |
| 8. Kubernetes | `make paper-kind` | the `deploy/k8s` stack on a 3-node kind cluster with 1, 2 and 4 gateway replicas: cross-replica single-flight coalescing, hit rate, availability while a gateway pod is killed |

## Statistics (`bench/paper/stats.py`)

Wilson intervals for proportions; percentile bootstrap (10,000 seeded
resamples) for percentiles, means and ratios; Wilcoxon signed-rank for paired
latencies; McNemar for paired binary outcomes (exact below 25 discordant
pairs); Holm–Bonferroni across families of tests; Cohen's kappa for rater
agreement; AUROC in Mann–Whitney form. Each is unit-tested against textbook
values.

## The failure contract (phase 7)

- C1: no 200 followed by silence; every 200 stream ends with `data: [DONE]`.
- C2: a failure after the first byte is `event: error`, then `data: [DONE]`.
- C3: a truncated answer is never cached; re-asked, it is not served back.
- C4: 503 only when no backend is left.

Target: zero violations.

## Definitions

- **False hit**: a served cache hit whose gold label says the two prompts are
  not paraphrases. Reported as a share of served hits (what a user sees) and as
  a false-positive rate over non-paraphrase lookups.
- **Coalescing efficiency**: for N concurrent identical cold requests costing
  `c` upstream calls, `(N − c) / (N − 1)`; 1.0 means one upstream call served all N.
