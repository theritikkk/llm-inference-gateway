# Real-model benchmark

- When: 2026-12-11T18:24:41+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`gemma3:4b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 1235 ms | 2276 ms | 15822 ms | 44539 ms | 734.7 s | 160 | 0 | 0 |
| cold | 26.2% | 1256 ms | 2148 ms | 11873 ms | 45988 ms | 627.9 s | 118 | 7 | 0 |
| repeat | 96.9% | 11 ms | 35 ms | 15 ms | 71 ms | 78.7 s | 5 | 7 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 734.7 s → 78.7 s (9.3× faster), upstream calls 160 → 5.
- Semantic recall (cold): 25/92 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 7, repeat 7 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g14-c` (g14) served g13's answer at similarity 0.9025
- cold: `g09-c` (g09) served g11's answer at similarity 0.8462
- cold: `g18-p3` (g18) served g17's answer at similarity 0.8461
- cold: `g19-p1` (g19) served g25's answer at similarity 0.8667
- cold: `g21-p2` (g21) served g40's answer at similarity 0.8471
- cold: `g14-p3` (g14) served g13's answer at similarity 0.9279
- cold: `g09-p2` (g09) served g11's answer at similarity 0.8604
- repeat: `g21-p2` (g21) served g40's answer at similarity 0.8471
- repeat: `g18-p3` (g18) served g17's answer at similarity 0.8461
- repeat: `g09-c` (g09) served g11's answer at similarity 0.8462
- repeat: `g19-p1` (g19) served g25's answer at similarity 0.8667
- repeat: `g14-c` (g14) served g13's answer at similarity 0.9025
- repeat: `g14-p3` (g14) served g13's answer at similarity 0.9279
- repeat: `g09-p2` (g09) served g11's answer at similarity 0.8604
