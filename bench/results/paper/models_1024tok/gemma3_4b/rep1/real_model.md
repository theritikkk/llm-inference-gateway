# Real-model benchmark

- When: 2026-12-11T21:45:49+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`gemma3:4b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 1024, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 1122 ms | 1731 ms | 14604 ms | 43647 ms | 731.1 s | 160 | 0 | 0 |
| cold | 26.2% | 1063 ms | 1967 ms | 8266 ms | 41317 ms | 564.0 s | 118 | 5 | 0 |
| repeat | 100.0% | 6 ms | 13 ms | 10 ms | 17 ms | 0.5 s | 0 | 5 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 731.1 s → 0.5 s (1589.4× faster), upstream calls 160 → 0.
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
