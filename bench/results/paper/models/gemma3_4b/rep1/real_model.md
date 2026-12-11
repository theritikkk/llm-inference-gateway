# Real-model benchmark

- When: 2026-12-11T18:00:30+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`gemma3:4b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 1214 ms | 1949 ms | 15238 ms | 45518 ms | 746.0 s | 160 | 0 | 0 |
| cold | 26.2% | 1073 ms | 1723 ms | 9310 ms | 37210 ms | 524.4 s | 118 | 5 | 0 |
| repeat | 96.9% | 12 ms | 47 ms | 17 ms | 61 ms | 73.9 s | 5 | 5 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 746.0 s → 73.9 s (10.1× faster), upstream calls 160 → 5.
- Semantic recall (cold): 19/87 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 5, repeat 5 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g13-p2` (g13) served g14's answer at similarity 0.9279
- cold: `g17-p1` (g17) served g18's answer at similarity 0.8461
- cold: `g40-p1` (g40) served g21's answer at similarity 0.8471
- cold: `g09-p2` (g09) served g11's answer at similarity 0.8604
- cold: `g23-p1` (g23) served g21's answer at similarity 0.855
- repeat: `g17-p1` (g17) served g18's answer at similarity 0.8461
- repeat: `g09-p2` (g09) served g11's answer at similarity 0.8604
- repeat: `g23-p1` (g23) served g21's answer at similarity 0.855
- repeat: `g13-p2` (g13) served g14's answer at similarity 0.9279
- repeat: `g40-p1` (g40) served g21's answer at similarity 0.8471
