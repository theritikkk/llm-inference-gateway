# Real-model benchmark

- When: 2026-12-11T20:50:33+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`llama3.2:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 1024, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 578 ms | 806 ms | 60650 ms | 101868 ms | 2504.8 s | 160 | 0 | 0 |
| cold | 25.6% | 704 ms | 1485 ms | 57551 ms | 99266 ms | 2062.7 s | 119 | 4 | 0 |
| repeat | 100.0% | 8 ms | 17 ms | 21 ms | 37 ms | 0.9 s | 0 | 4 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 2504.8 s → 0.9 s (2693.3× faster), upstream calls 160 → 0.
- Semantic recall (cold): 19/87 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 4, repeat 4 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g13-p2` (g13) served g14's answer at similarity 0.9279
- cold: `g40-p1` (g40) served g21's answer at similarity 0.8471
- cold: `g09-p2` (g09) served g11's answer at similarity 0.8604
- cold: `g23-p1` (g23) served g21's answer at similarity 0.855
- repeat: `g09-p2` (g09) served g11's answer at similarity 0.8604
- repeat: `g23-p1` (g23) served g21's answer at similarity 0.855
- repeat: `g13-p2` (g13) served g14's answer at similarity 0.9279
- repeat: `g40-p1` (g40) served g21's answer at similarity 0.8471
