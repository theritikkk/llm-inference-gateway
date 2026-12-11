# Real-model benchmark

- When: 2026-12-10T21:35:42+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`llama3.2:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 597 ms | 964 ms | 30984 ms | 36513 ms | 1255.0 s | 160 | 0 | 0 |
| cold | 3.8% | 616 ms | 1073 ms | 30459 ms | 33456 ms | 1185.3 s | 154 | 1 | 0 |
| repeat | 12.5% | 828 ms | 1376 ms | 30914 ms | 34311 ms | 1093.1 s | 140 | 3 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 1255.0 s → 1093.1 s (1.1× faster), upstream calls 160 → 140.
- Semantic recall (cold): 2/87 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 1, repeat 3 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g11-p1` (g11) served g09's answer at similarity 0.884
- repeat: `g11-p3` (g11) served g09's answer at similarity 0.8884
- repeat: `g11-p1` (g11) served g09's answer at similarity 0.884
- repeat: `g11-p2` (g11) served g09's answer at similarity 0.8776
