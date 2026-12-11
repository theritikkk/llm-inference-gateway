# Real-model benchmark

- When: 2026-12-11T19:34:12+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`gemma3:4b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 1229 ms | 1888 ms | 15535 ms | 42635 ms | 695.2 s | 160 | 0 | 0 |
| cold | 25.6% | 1147 ms | 2185 ms | 9880 ms | 43561 ms | 543.3 s | 119 | 6 | 0 |
| repeat | 96.9% | 7 ms | 24 ms | 10 ms | 36 ms | 66.9 s | 5 | 6 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 695.2 s → 66.9 s (10.4× faster), upstream calls 160 → 5.
- Semantic recall (cold): 19/88 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 6, repeat 6 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g25-p1` (g25) served g19's answer at similarity 0.8667
- cold: `g14-p3` (g14) served g13's answer at similarity 0.9279
- cold: `g40-p1` (g40) served g21's answer at similarity 0.8471
- cold: `g14-c` (g14) served g13's answer at similarity 0.9025
- cold: `g09-p2` (g09) served g11's answer at similarity 0.8604
- cold: `g23-p1` (g23) served g21's answer at similarity 0.855
- repeat: `g40-p1` (g40) served g21's answer at similarity 0.8471
- repeat: `g09-p2` (g09) served g11's answer at similarity 0.8604
- repeat: `g14-p3` (g14) served g13's answer at similarity 0.9279
- repeat: `g23-p1` (g23) served g21's answer at similarity 0.855
- repeat: `g25-p1` (g25) served g19's answer at similarity 0.8667
- repeat: `g14-c` (g14) served g13's answer at similarity 0.9025
