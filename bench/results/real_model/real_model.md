# Real-model benchmark

- When: 2026-12-09T22:56:56+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`gemma3:4b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 1603 ms | 2763 ms | 19946 ms | 59301 ms | 966.2 s | 160 | 0 | 0 |
| cold | 25.0% | 1474 ms | 2658 ms | 13167 ms | 51024 ms | 648.9 s | 120 | 5 | 0 |
| repeat | 96.9% | 8 ms | 23 ms | 12 ms | 33 ms | 69.4 s | 5 | 5 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 966.2 s → 69.4 s (13.9× faster), upstream calls 160 → 5.
- Semantic recall (cold): 26/91 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 5, repeat 5 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g13-p2` (g13) served g14's answer at similarity 0.9025
- cold: `g25-p1` (g25) served g19's answer at similarity 0.8667
- cold: `g40-p1` (g40) served g21's answer at similarity 0.8427
- cold: `g02-c` (g02) served g01's answer at similarity 0.8865
- cold: `g23-p1` (g23) served g21's answer at similarity 0.855
- repeat: `g13-p2` (g13) served g14's answer at similarity 0.9025
- repeat: `g25-p1` (g25) served g19's answer at similarity 0.8667
- repeat: `g23-p1` (g23) served g21's answer at similarity 0.855
- repeat: `g02-c` (g02) served g01's answer at similarity 0.8865
- repeat: `g40-p1` (g40) served g21's answer at similarity 0.8427
