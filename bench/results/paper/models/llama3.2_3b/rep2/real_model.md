# Real-model benchmark

- When: 2026-12-10T22:42:02+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`llama3.2:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 750 ms | 1166 ms | 36172 ms | 46953 ms | 1434.1 s | 160 | 0 | 0 |
| cold | 1.2% | 738 ms | 1599 ms | 34763 ms | 37860 ms | 1364.6 s | 158 | 0 | 0 |
| repeat | 10.0% | 778 ms | 1284 ms | 30510 ms | 38179 ms | 1175.9 s | 144 | 3 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 1434.1 s → 1175.9 s (1.2× faster), upstream calls 160 → 144.
- Semantic recall (cold): 1/92 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 0, repeat 3 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- repeat: `g11-p1` (g11) served g09's answer at similarity 0.9063
- repeat: `g11-p3` (g11) served g09's answer at similarity 0.9356
- repeat: `g11-p2` (g11) served g09's answer at similarity 0.9075
