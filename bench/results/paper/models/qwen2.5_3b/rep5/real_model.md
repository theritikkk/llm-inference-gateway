# Real-model benchmark

- When: 2026-12-10T20:36:38+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`qwen2.5:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 517 ms | 823 ms | 26014 ms | 32061 ms | 912.0 s | 160 | 0 | 0 |
| cold | 22.5% | 483 ms | 837 ms | 19348 ms | 31383 ms | 697.6 s | 124 | 8 | 0 |
| repeat | 75.0% | 10 ms | 753 ms | 12 ms | 34236 ms | 316.0 s | 40 | 8 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 912.0 s → 316.0 s (2.9× faster), upstream calls 160 → 40.
- Semantic recall (cold): 17/88 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 8, repeat 8 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g25-p1` (g25) served g19's answer at similarity 0.8667
- cold: `g14-p3` (g14) served g13's answer at similarity 0.9279
- cold: `g09-c` (g09) served g11's answer at similarity 0.8462
- cold: `g40-p1` (g40) served g21's answer at similarity 0.8471
- cold: `g14-c` (g14) served g13's answer at similarity 0.9025
- cold: `g09-p2` (g09) served g11's answer at similarity 0.8604
- cold: `g01-c` (g01) served g02's answer at similarity 0.8865
- cold: `g17-p1` (g17) served g18's answer at similarity 0.8461
- repeat: `g01-c` (g01) served g02's answer at similarity 0.8865
- repeat: `g40-p1` (g40) served g21's answer at similarity 0.8471
- repeat: `g09-c` (g09) served g11's answer at similarity 0.8462
- repeat: `g09-p2` (g09) served g11's answer at similarity 0.8604
- repeat: `g14-p3` (g14) served g13's answer at similarity 0.9279
- repeat: `g25-p1` (g25) served g19's answer at similarity 0.8667
- repeat: `g17-p1` (g17) served g18's answer at similarity 0.8461
- repeat: `g14-c` (g14) served g13's answer at similarity 0.9025
