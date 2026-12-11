# Real-model benchmark

- When: 2026-12-11T00:40:40+00:00
- Machine: Darwin arm64 / Python 3.11.11
- Backend: ollama (`llama3.2:3b`)
- Gateway: threshold 0.84, embedder `fastembed:BAAI/bge-small-en-v1.5:384:v1`, lookup budget 500.0 ms
- Corpus: 160 prompts, 40 topic groups, concurrency 4, max_tokens 256, temperature 0

| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cache_off | 0.0% | 581 ms | 1041 ms | 30711 ms | 33838 ms | 1234.5 s | 160 | 0 | 0 |
| cold | 3.1% | 865 ms | 1445 ms | 30358 ms | 34472 ms | 1192.2 s | 155 | 1 | 0 |
| repeat | 14.4% | 763 ms | 1209 ms | 29353 ms | 32158 ms | 1047.9 s | 137 | 3 | 0 |

## Reading it

- Repeat traffic vs cache off: wall 1234.5 s → 1047.9 s (1.2× faster), upstream calls 160 → 137.
- Semantic recall (cold): 2/95 paraphrases were served the correct cached answer after an earlier prompt of the same group (no exact match is possible for these). With concurrency > 1 some of those earlier answers were still in flight.
- Wrong-group hits are matched by replayed text, not guessed: cold 1, repeat 3 (0 hits could not be attributed).
- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.

- cold: `g11-p3` (g11) served g09's answer at similarity 0.9356
- repeat: `g11-p1` (g11) served g09's answer at similarity 0.9063
- repeat: `g11-p2` (g11) served g09's answer at similarity 0.9076
- repeat: `g11-p3` (g11) served g09's answer at similarity 0.9356
