# Real-model benchmark

- When: 2026-12-11T18:49:30+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`gemma3:4b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 1494 ms | 2504 ms | 18271 ms | 52007 ms | 841.0 s | 160 | 0 | 0 |
| cold | 25.6% | 1200 ms | 2208 ms | 11631 ms | 39630 ms | 555.6 s | 119 | 4 | 0 |
| repeat | 96.2% | 6 ms | 19 ms | 9 ms | 23 ms | 86.7 s | 6 | 4 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 841.0 s → 86.7 s (9.7× faster), upstream calls 160 → 6.
- Semantic recall (cold): 23/90 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 4, repeat 4 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g11-p3` (g11) served g09's answer at similarity 0.8742
- cold: `g21-p2` (g21) served g40's answer at similarity 0.8471
- cold: `g19-p1` (g19) served g25's answer at similarity 0.8667
- cold: `g13-p2` (g13) served g14's answer at similarity 0.9025
- repeat: `g19-p1` (g19) served g25's answer at similarity 0.8667
- repeat: `g13-p2` (g13) served g14's answer at similarity 0.9025
- repeat: `g11-p3` (g11) served g09's answer at similarity 0.8742
- repeat: `g21-p2` (g21) served g40's answer at similarity 0.8471
