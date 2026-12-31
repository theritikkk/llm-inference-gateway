# Speed table, night of 30-31 December 2026

Measured on the MacBook Air M3 (16 GB, fanless), on mains power, Low Power Mode
off, my Ollama 0.40.26 on port 11435 with `OLLAMA_NUM_PARALLEL=4`. One run per
model: the cache-off phase only (160 requests, 256 max tokens, concurrency 4;
2 for the 12-14B models), a 5-minute cool-down before each model.
Raw data: `experiments/speed_rerun/results/speed_table_20261231/` (not in git).

Decode speed is per request: completion tokens / (end-to-end time - time to
first token). "First" and "last quarter" are the first and last 40 requests in
the order they finished.

| # | model | requests ok | decode tok/s median | first quarter | last quarter | wall (s) |
|---|---|---|---|---|---|---|
| 1 | qwen2.5:7b (start) | 160 | 9.9 | 12.8 | 9.7 | 915 |
| 2 | qwen2.5:0.5b | 159 | 116.6 | 117.1 | 116.2 | 87 |
| 3 | qwen2.5:3b | 160 | 26.0 | 29.5 | 21.8 | 323 |
| 4 | llama3.2:3b | 160 | 21.1 | 28.2 | 20.8 | 453 |
| 5 | gemma3:4b | 160 | 18.5 | 21.2 | 15.3 | 246 |
| 6 | phi4-mini:3.8b | 160 | 17.1 | 22.6 | 16.8 | 510 |
| 7 | mistral:7b | 160 | 9.5 | 12.2 | 9.5 | 998 |
| 8 | olmo2:7b | 160 | 8.1 | 11.6 | 7.5 | 536 |
| 9 | qwen2.5:7b (middle) | 160 | 9.2 | 12.4 | 9.1 | 988 |
| 10 | falcon3:7b | 160 | 9.2 | 12.2 | 9.1 | 1052 |
| 11 | llama3.1:8b | 160 | 8.9 | 11.6 | 8.8 | 1038 |
| 12 | granite3.3:8b | 160 | 8.3 | 10.7 | 8.0 | 767 |
| 13 | gemma3:12b (conc. 2) | 160 | 5.2 | 5.8 | 5.1 | 1540 |
| 14 | phi4:14b (conc. 2) | 160 | 4.4 | 4.5 | 4.3 | 4555 |
| 15 | qwen2.5:14b (conc. 2) | 160 | 4.8 | 4.9 | 4.8 | 3228 |
| 16 | qwen2.5:7b (end) | 160 | 9.5 | 12.3 | 9.4 | 966 |

What the data shows:

- The one failed request (qwen2.5:0.5b, g26-p2) is the known repetition loop that
  Ollama aborts ("token repeat limit reached"); the gateway in this run did not yet
  have the loop guard.
- qwen2.5:7b measured three times across the night: 9.9, 9.2 and 9.5 tok/s. The
  spread is about 7 %, so the table is comparable across the night.
- Every model from 3B to 8B starts faster and settles about 20-30 % lower within
  its run, even after a 5-minute cool-down. The 0.5B model and the 12-14B models
  (concurrency 2) do not show this.
- `pmset -g therm` recorded no thermal or performance warning at any of 770
  checks. Free memory fell as low as 7 %.

Possible explanations (not measured): the fanless Air heating up and lowering its
clock within each run, without macOS raising a thermal warning level; or the first
requests of a run sharing the GPU with fewer busy slots. Telling these apart needs
a clock or power log, which macOS on this Mac does not give without root.
