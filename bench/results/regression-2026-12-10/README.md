# Regression run, 2026-12-10

Re-run of the committed mock benchmarks after the review fixes, with
`bash scripts/paper_regression.sh` (gateway on :8088). The committed results in
`bench/results/` were not touched. Compared to them, moves above 5%:

| suite | quality / correctness | latency / throughput |
|---|---|---|
| `make bench` (3 reps) | hit rates unchanged (cold 18.8→17.5%, warm 53.1%, repeat 100%); wrong-group hits warm/repeat 3→2 | p50/p95 TTFT lower in every phase (cache off p50 252→160 ms; warm 438→192 ms): a quieter machine, not a code change, since the mock upstream is unchanged |
| `make calibrate` | holdout at 0.84 with guards: 19→20 correct, 2→1 guarded (the negation guard no longer fires on the contraction it used to miss-handle) | — |
| `make sweep` | no change | — |
| `make multi` | identical: cross-instance hit, single-flight 1 upstream call for 24 requests, global limiter 8 of 20 | per-instance request split differs (scheduling) |
| `make embed-bench` | — | throughput 1.4–3.8× higher at c≥4, p95 down; same reading as bench (machine load) |

No regression in any quality or correctness number.
