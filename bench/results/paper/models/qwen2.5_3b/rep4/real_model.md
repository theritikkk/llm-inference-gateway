# Real-model benchmark

- When: 2026-12-10T20:04:27+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`qwen2.5:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 507 ms | 878 ms | 26858 ms | 34374 ms | 963.9 s | 160 | 0 | 0 |
| cold | 19.4% | 496 ms | 890 ms | 21934 ms | 33506 ms | 740.5 s | 129 | 3 | 0 |
| repeat | 74.4% | 6 ms | 927 ms | 9 ms | 30232 ms | 308.1 s | 41 | 4 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 963.9 s → 308.1 s (3.1× faster), upstream calls 160 → 41.
- Semantic recall (cold): 21/95 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 3, repeat 4 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g13-p2` (g13) served g14's answer at similarity 0.9025
- cold: `g25-p1` (g25) served g19's answer at similarity 0.8667
- cold: `g17-p1` (g17) served g18's answer at similarity 0.8461
- repeat: `g25-p1` (g25) served g19's answer at similarity 0.8667
- repeat: `g01-c` (g01) served g02's answer at similarity 0.8865
- repeat: `g13-p2` (g13) served g14's answer at similarity 0.9025
- repeat: `g17-p1` (g17) served g18's answer at similarity 0.8461
