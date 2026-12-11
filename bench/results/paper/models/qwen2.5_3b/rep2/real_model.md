# Real-model benchmark

- When: 2026-12-10T18:09:28+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`qwen2.5:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 609 ms | 1021 ms | 29550 ms | 36518 ms | 1026.8 s | 160 | 0 | 0 |
| cold | 18.1% | 513 ms | 1241 ms | 22015 ms | 34894 ms | 774.4 s | 131 | 4 | 0 |
| repeat | 73.8% | 6 ms | 781 ms | 8 ms | 30198 ms | 321.5 s | 42 | 4 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 1026.8 s → 321.5 s (3.2× faster), upstream calls 160 → 42.
- Semantic recall (cold): 18/92 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 4, repeat 4 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g14-c` (g14) served g13's answer at similarity 0.9025
- cold: `g18-p3` (g18) served g17's answer at similarity 0.8461
- cold: `g19-p1` (g19) served g25's answer at similarity 0.8667
- cold: `g14-p3` (g14) served g13's answer at similarity 0.9279
- repeat: `g18-p3` (g18) served g17's answer at similarity 0.8461
- repeat: `g19-p1` (g19) served g25's answer at similarity 0.8667
- repeat: `g14-c` (g14) served g13's answer at similarity 0.9025
- repeat: `g14-p3` (g14) served g13's answer at similarity 0.9279
