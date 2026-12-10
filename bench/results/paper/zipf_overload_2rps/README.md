# Zipf traffic, overloaded (kept as the overload case)

First run of `make paper-zipf` at 2 requests/s against a mock with only 4
slots at gemma3:4b's measured speed (1.6 s TTFT, 4.5 tok/s, 200 tokens):
capacity was ~0.09 requests/s, so offered load was ~20x capacity. Misses queued
until the gateway's 30 s admission timeout and returned 503 (TTFT p50 ~30 s;
40-78% of requests failed). Cache hits were still served at p50 4-6 ms, and the
hit rate rose with skew (9.4% at s=0.8, 25.2% at s=1.0, 47.7% at s=1.2).

Not a measurement of steady-state latency: the main run (`../zipf/`) keeps
utilisation under ~50%.
