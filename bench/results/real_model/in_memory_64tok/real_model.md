# Real-model benchmark

- When: 2026-12-09T21:59:36+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`gemma3:4b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 64, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 16016 ms | 19951 ms | 20366 ms | 25582 ms | 806.0 s | 160 | 0 | 0 |
| cold | 13.1% | 17153 ms | 25921 ms | 22264 ms | 33386 ms | 860.0 s | 139 | 3 | 0 |
| repeat | 48.8% | 9576 ms | 22652 ms | 17518 ms | 29377 ms | 539.6 s | 82 | 4 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 806.0 s → 539.6 s (1.5× faster), upstream calls 160 → 82.
- Semantic recall (cold): 10/91 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 3, repeat 4 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g09-c` (g09) served g11's answer at similarity 0.8462
- cold: `g14-p3` (g14) served g13's answer at similarity 0.9279
- cold: `g09-p2` (g09) served g11's answer at similarity 0.8604
- repeat: `g14-c` (g14) served g13's answer at similarity 0.9025
- repeat: `g09-c` (g09) served g11's answer at similarity 0.8462
- repeat: `g09-p2` (g09) served g11's answer at similarity 0.8604
- repeat: `g14-p3` (g14) served g13's answer at similarity 0.9279
