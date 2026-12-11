# Real-model benchmark

- When: 2026-12-10T18:58:18+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`qwen2.5:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 585 ms | 1225 ms | 28506 ms | 50027 ms | 1136.0 s | 160 | 0 | 0 |
| cold | 23.1% | 714 ms | 1375 ms | 28587 ms | 59662 ms | 1158.9 s | 123 | 5 | 0 |
| repeat | 72.5% | 20 ms | 1990 ms | 29 ms | 58399 ms | 631.0 s | 44 | 5 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 1136.0 s → 631.0 s (1.8× faster), upstream calls 160 → 44.
- Semantic recall (cold): 22/90 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 5, repeat 5 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g11-p3` (g11) served g09's answer at similarity 0.8742
- cold: `g21-p2` (g21) served g40's answer at similarity 0.8471
- cold: `g19-p1` (g19) served g25's answer at similarity 0.8667
- cold: `g01-c` (g01) served g02's answer at similarity 0.8865
- cold: `g13-p2` (g13) served g14's answer at similarity 0.9025
- repeat: `g19-p1` (g19) served g25's answer at similarity 0.8667
- repeat: `g13-p2` (g13) served g14's answer at similarity 0.9025
- repeat: `g11-p3` (g11) served g09's answer at similarity 0.8742
- repeat: `g21-p2` (g21) served g40's answer at similarity 0.8471
- repeat: `g01-c` (g01) served g02's answer at similarity 0.8865
