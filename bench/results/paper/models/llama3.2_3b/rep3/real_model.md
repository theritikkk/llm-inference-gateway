# Real-model benchmark

- When: 2026-12-10T23:42:40+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`llama3.2:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 582 ms | 941 ms | 31082 ms | 34595 ms | 1245.8 s | 160 | 0 | 0 |
| cold | 5.0% | 754 ms | 1558 ms | 36723 ms | 38773 ms | 1339.3 s | 152 | 3 | 0 |
| repeat | 12.5% | 844 ms | 1202 ms | 29650 ms | 31689 ms | 1048.1 s | 140 | 3 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 1245.8 s → 1048.1 s (1.2× faster), upstream calls 160 → 140.
- Semantic recall (cold): 3/90 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 3, repeat 3 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g11-p3` (g11) served g09's answer at similarity 0.8742
- cold: `g11-p2` (g11) served g09's answer at similarity 0.8701
- cold: `g11-p1` (g11) served g09's answer at similarity 0.8588
- repeat: `g11-p1` (g11) served g09's answer at similarity 0.8588
- repeat: `g11-p2` (g11) served g09's answer at similarity 0.8701
- repeat: `g11-p3` (g11) served g09's answer at similarity 0.8742
