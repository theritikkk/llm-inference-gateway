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
| 2b. Verify before serving | `make paper-verify` | a local LLM (qwen2.5:0.5b / 3b, gemma3:4b) asked "same question?" for every candidate hit of the held-out test pairs; precision / recall / false-hit rate vs similarity alone, McNemar at 0.84, added latency |
| 2c. GPTCache baseline | `make paper-gptcache` | the same pairs scored exactly as GPTCache 0.1.44 does (default ONNX + distance pipeline, and its ONNX cross-encoder evaluator), checked against GPTCache's own put/get; same metrics and threshold selection as ours |
| 2d. Real traffic | `make paper-lmsys` | 20,000 English first turns from LMSYS-Chat-1M (gated; text stays local) replayed in order: the hit rate a semantic cache would see per threshold, split into exact repeats and paraphrase-only hits |
| 4. Answer quality | `make paper-judge` | each served semantic hit graded correct / partial / wrong against the model's own answer to the asked question: local qwen2.5:7b on everything, gpt-4o-mini on everything and gpt-4o on a 300-item sample when `OPENAI_API_KEY` is set (hard stop at $4); 200 items blind-labeled by two people (`label.html`); Cohen's kappa between every pair of raters |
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
- C4: 503 only when no backend is left (counted on uncached requests: a cache
  hit can be served while every backend is down).

Target: zero violations.

## Definitions

- **False hit**: a served cache hit whose gold label says the two prompts are
  not paraphrases. Reported as a share of served hits (what a user sees) and as
  a false-positive rate over non-paraphrase lookups.
- **Coalescing efficiency**: for N concurrent identical cold requests costing
  `c` upstream calls, `(N − c) / (N − 1)`; 1.0 means one upstream call served all N.
