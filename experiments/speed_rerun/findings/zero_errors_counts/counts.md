# What 200 OK hides: counts from the saved request records

Made by `count.py` (read-only) on 2026-12-31 from `experiments/speed_rerun/results/` (untracked). Loop = `find_loop` from `src/gateway/loops.py` with its default limits, on answers that hit max_tokens. The table counts every request, cache hits included, so one loop text can be counted more than once; "distinct" counts unique texts.

| set | model | requests | errors | 200 OK | cut off at max_tokens | of those, ending in a loop | distinct loop texts | empty answers |
|---|---|---|---|---|---|---|---|---|
| 256 tokens, 4 at once, 5 reps | falcon3_7b | 2400 | 0 | 2400 | 2100 | 0 | 0 | 15 |
| 256 tokens, 4 at once, 5 reps | gemma3_4b | 2400 | 0 | 2400 | 117 | 0 | 0 | 0 |
| 256 tokens, 4 at once, 5 reps | granite3.3_8b | 2400 | 0 | 2400 | 272 | 0 | 0 | 0 |
| 256 tokens, 4 at once, 5 reps | llama3.1_8b | 2400 | 0 | 2400 | 1359 | 0 | 0 | 0 |
| 256 tokens, 4 at once, 5 reps | llama3.2_3b | 2400 | 0 | 2400 | 2168 | 0 | 0 | 0 |
| 256 tokens, 4 at once, 5 reps | mistral_7b | 2400 | 0 | 2400 | 1365 | 0 | 0 | 0 |
| 256 tokens, 4 at once, 5 reps | olmo2_7b | 2400 | 0 | 2400 | 298 | 0 | 0 | 0 |
| 256 tokens, 4 at once, 5 reps | phi4-mini_3.8b | 2400 | 0 | 2400 | 1262 | 0 | 0 | 0 |
| 256 tokens, 4 at once, 5 reps | qwen2.5_0.5b | 2400 | 1 | 2399 | 1593 | 0 | 0 | 0 |
| 256 tokens, 4 at once, 5 reps | qwen2.5_3b | 2400 | 0 | 2400 | 794 | 0 | 0 | 0 |
| 256 tokens, 4 at once, 5 reps | qwen2.5_7b | 2400 | 0 | 2400 | 1381 | 0 | 0 | 0 |
| 256 tokens, 2 at once, 5 reps | gemma3_12b | 2400 | 0 | 2400 | 54 | 0 | 0 | 0 |
| 256 tokens, 2 at once, 5 reps | phi4_14b | 2400 | 0 | 2400 | 1751 | 0 | 0 | 0 |
| 256 tokens, 2 at once, 5 reps | qwen2.5_14b | 2400 | 0 | 2400 | 538 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | falcon3_7b | 480 | 0 | 480 | 3 | 1 | 1 | 3 |
| 1,024 tokens, 1 rep | gemma3_12b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | gemma3_4b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | granite3.3_8b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | llama3.1_8b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | llama3.2_3b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | mistral_7b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | olmo2_7b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | phi4-mini_3.8b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | phi4_14b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | qwen2.5_0.5b | 480 | 0 | 480 | 52 | 27 | 19 | 0 |
| 1,024 tokens, 1 rep | qwen2.5_14b | 480 | 0 | 480 | 0 | 0 | 0 | 0 |
| 1,024 tokens, 1 rep | qwen2.5_3b | 480 | 0 | 480 | 1 | 1 | 1 | 0 |
| 1,024 tokens, 1 rep | qwen2.5_7b | 480 | 0 | 480 | 1 | 0 | 0 | 0 |

- 256 tokens, 4 at once, 5 reps (`results/models/`): 26400 requests, 1 errors, 12709 cut off, 0 of them ending in a loop, 15 empty.
- 256 tokens, 2 at once, 5 reps (`results/models_concurrency2/`): 7200 requests, 0 errors, 2343 cut off, 0 of them ending in a loop, 0 empty.
- 1,024 tokens, 1 rep (`results/models_1024tok/`): 6720 requests, 0 errors, 57 cut off, 29 of them ending in a loop, 3 empty.

qwen2.5:0.5b, every saved run except results/damaged (22 request files), cache hits left out: 7995 generated answers; Ollama's repeat limit fired 11 times; 6 streams ended without the final event; other errors 0; 137 answers (41 distinct texts) looped until max_tokens and came back as 200 OK.
