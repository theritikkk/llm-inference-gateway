# Real-model benchmark

- When: 2026-12-11T19:12:21+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`gemma3:4b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 1278 ms | 2161 ms | 15875 ms | 43864 ms | 743.2 s | 160 | 0 | 0 |
| cold | 24.4% | 1106 ms | 1848 ms | 10938 ms | 42851 ms | 547.0 s | 121 | 3 | 0 |
| repeat | 96.2% | 6 ms | 22 ms | 9 ms | 38 ms | 76.1 s | 6 | 3 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 743.2 s → 76.1 s (9.8× faster), upstream calls 160 → 6.
- Semantic recall (cold): 24/95 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 3, repeat 3 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g13-p2` (g13) served g14's answer at similarity 0.9025
- cold: `g09-p2` (g09) served g11's answer at similarity 0.853
- cold: `g25-p1` (g25) served g19's answer at similarity 0.8667
- repeat: `g25-p1` (g25) served g19's answer at similarity 0.8667
- repeat: `g09-p2` (g09) served g11's answer at similarity 0.853
- repeat: `g13-p2` (g13) served g14's answer at similarity 0.9025
