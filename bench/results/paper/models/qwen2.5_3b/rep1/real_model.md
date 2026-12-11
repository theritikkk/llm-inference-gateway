# Real-model benchmark

- When: 2026-12-10T10:32:16+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`qwen2.5:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 488 ms | 815 ms | 25929 ms | 32696 ms | 914.9 s | 160 | 0 | 0 |
| cold | 22.5% | 517 ms | 1062 ms | 18957 ms | 38620 ms | 769.9 s | 124 | 3 | 0 |
| repeat | 73.1% | 7 ms | 962 ms | 9 ms | 29181 ms | 313.5 s | 43 | 3 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 914.9 s → 313.5 s (2.9× faster), upstream calls 160 → 43.
- Semantic recall (cold): 15/87 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 3, repeat 3 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g13-p2` (g13) served g14's answer at similarity 0.9279
- cold: `g17-p1` (g17) served g18's answer at similarity 0.8461
- cold: `g40-p1` (g40) served g21's answer at similarity 0.8471
- repeat: `g17-p1` (g17) served g18's answer at similarity 0.8461
- repeat: `g13-p2` (g13) served g14's answer at similarity 0.9279
- repeat: `g40-p1` (g40) served g21's answer at similarity 0.8471
