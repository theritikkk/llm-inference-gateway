# Experiment 2: prompt length vs latency on Ollama, direct and through the gateway

**Question.** How do time to first token (TTFT) and time per output token
(TPOT) grow with prompt length on a local model, and what does the gateway
add on top?

**Short answer.**

- **Prompt length dominates.** From 128 to 16,384 prompt tokens, TTFT grows
  from 0.5 s to 91 s on llama3.2:3b and from 2 s to 210 s on llama3.1:8b
  (p50). It grows faster than linearly: Ollama's prompt speed falls from about
  290 to 184 tokens/s (3b) and from about 113 to 79 tokens/s (8b) at 16k.
- **Long prompts also slow every output token**: TPOT doubles on 3b (35 ->
  72 ms) and rises 1.5x on 8b (97 -> 148 ms) between 128 and 16k prompt tokens.
- **The gateway's own cost is not measurable here.** Paired with a direct
  request of the same length in the same round, the gateway's median TTFT
  difference is between -2.1 s and +2.0 s at every length, with no
  consistent sign, and its TPOT is the same within noise. Any gateway
  overhead is well below the run-to-run noise of the model, which is seconds
  at long prompts. The cache lookup (embedding the prompt) does not show
  either.
- **Two gateway bugs found and fixed** before the numbers above were
  possible: long prompts were silently cut to Ollama's default context, and a
  long prompt read was cut off as a "stall". Details below.
- **Order effect:** a request right after a 16k-token request is slower
  (median 1.16x on 3b, 4.0x on 8b, up to 15x). That is the main source of the
  outliers in the tables.

## Setup

| | |
|---|---|
| Models | `llama3.2:3b` (digest a80c4f17acd5) and `llama3.1:8b` (46e0c10c039e), Ollama's default quantisation, already on the machine. |
| Ollama | 0.40.21, started by `stack.sh` with `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_KEEP_ALIVE=60m`, a fresh server per model. One request at a time. |
| Context | `num_ctx` 20480 on every request, direct and through the gateway (the same value, so the model is never reloaded: `load_duration` was at most 0.01 s on every direct request; `ollama ps` showed CONTEXT 20480). |
| Gateway | Commit `c7ff575` (3b, 8b main and output sweep) and `aa78b4e` (8b 16k re-run after the stall fix); one Ollama backend, `options: {num_ctx: 20480}`, `max_concurrency` 1, `first_token_timeout_s` 900, `stream_idle_timeout_s` 120. Cache on, embedder `fastembed` BAAI/bge-small-en-v1.5 (local, offline), Redis 8.12.2 db 6, tenant limits far above use. Exact backend config: `results/<model>/gateway_backends.json`. |
| Arms | `direct`: Ollama `/api/chat`, streamed, the gateway's own upstream call. `gw_bypass`: gateway `/v1/chat/completions` with `x-gateway-cache-bypass: 1`. `gw_cache`: the same with the cache on (always a miss: every prompt is new). |
| Prompts | `[<random 64-bit tag>]` + N random common English words + a fixed instruction to write a long story. N from a 2-point calibration per model (about 1.0 token per word). The tag at the start means Ollama cannot reuse the KV cache of any earlier prompt. Lengths 128, 256, 512, 1k, 2k, 4k, 8k, 16k tokens; the actual count (Ollama's `prompt_eval_count`, `usage.prompt_tokens` through the gateway) is recorded for every request and was within 10 tokens of the target (at most 2.3 %, at 128 tokens) (table column "prompt tokens"). |
| Generation | `temperature` 0, `seed` 7, 128 output tokens (`num_predict` / `max_tokens`). Output sweep: 32, 128, 512, 1024 tokens at 1k and 8k prompts, direct and `gw_bypass`. |
| Order and repeats | Main: 5 rounds; in each round all 24 (length, arm) cells in random order. Output sweep: 3 rounds of 16 cells. Before each round and at the end, the same-sized 1k-token control request (new tag) to watch for drift. Random seeds 20261223-20261226 and 20261230 (one per run, so no prompt repeats across runs). 2 warm-up requests per arm, not counted. |
| Client | `bench.py`, Python 3.11.11, httpx 0.29.0, one request at a time. TTFT = send to the first chunk with content. TPOT = (last content chunk - first) / (tokens - 1), the same for every arm. For direct requests, Ollama's own `prompt_eval_duration` and `eval_duration` are also kept. |
| Machine | Apple M3, 8 cores, 16 GB, macOS 27.2.1, on AC power, **Low Power Mode off** (checked by the runner before each model), Docker closed, `caffeinate` on. |

`dirty: true` in the `*_meta.json` files comes from the untracked `results/`
directory inside `experiments/prompt_length/`; the code was at the commit
shown. During the 8b output sweep, `bench.py` gained an `--arms` option on
disk; the running process was not affected, and the option is in `aa78b4e`.

## Commands

```bash
# stop any Ollama server you run yourself first; the runner starts its own
RESULTS=experiments/prompt_length/results MODELS="llama3.2:3b llama3.1:8b" \
  bash experiments/prompt_length/run_all.sh
# 8b 16k re-run after the stall fix (aa78b4e)
OUT=experiments/prompt_length/results/llama3.1_8b/fix16k MODEL=llama3.1:8b \
  bash experiments/prompt_length/stack.sh start
python experiments/prompt_length/bench.py main --model llama3.1:8b \
  --out experiments/prompt_length/results/llama3.1_8b/fix16k --seed 20261230 \
  --reps 5 --lengths 16384 --arms direct,gw_bypass,gw_cache
OUT=experiments/prompt_length/results/llama3.1_8b/fix16k bash experiments/prompt_length/stack.sh stop
python experiments/prompt_length/analyze.py experiments/prompt_length/results
```

## Bugs found on the way (and fixed)

1. **Long prompts were silently cut** (`a21c527`). The gateway never sent
   `num_ctx`, so Ollama used its default context (4,096 tokens here) and
   dropped the start of longer prompts with no error: a 14,000-token prompt
   was read as 2,050 tokens and answered anyway. Backends now take
   `"options": {"num_ctx": ...}`. Every caller of a model must use the same
   value, or Ollama reloads the model.
2. **A long prompt read was cut off as a "stall"** (`aa78b4e`). Ollama sends
   nothing while it reads the prompt. The gateway's httpx read timeout (the
   stream idle limit, 120 s here) fired before the first-token limit (900 s),
   so all 10 gateway requests with a 16k prompt on the 8b model failed with
   503 after 120 s (direct ones worked; they take about 210 s). The first-token
   limit now covers the wait for the first event and the idle limit only the
   gaps after it, for both Ollama and OpenAI-compatible backends. Those 10
   failures are kept in `main.jsonl`; the 16k rows for 8b in the tables come
   from the re-run (`fix16k/`, all 15 requests ok).
   With the default limits (both 30 s), a prompt that takes longer than 30 s
   to read still fails, by design: for long prompts on a local model, raise
   `first_token_timeout_s`.
3. **Environment, not code:** with macOS Low Power Mode on, a smoke run was
   about 3x slower (TPOT 82-117 ms vs 25-35 ms, 8k TTFT 70 s vs 24 s on 3b).
   And Ollama keeps recent prompts: re-running with the same random seed gave
   a 1,023-token prefill in 0.04 s. Hence one seed per run and a fresh server
   per model; no request in the results has a prefill speed above 3x the
   median of its length.

## Results

Full tables (p50/p95/p99, min-max, paired gateway - direct, prefill speed,
output sweep, controls, failures): `results/summary.md`; raw records
`results/<model>/*.jsonl`. With 5 runs, p95 and p99 are the slowest run.

### TTFT and TPOT vs prompt length (p50 of 5; TTFT s / TPOT ms)

| prompt tokens | 3b direct | 3b gateway, bypass | 3b gateway, cache | 8b direct | 8b gateway, bypass | 8b gateway, cache |
|---|---|---|---|---|---|---|
| 128 | 0.50 / 34.6 | 0.50 / 33.0 | 0.60 / 36.9 | 1.98 / 96.8 | 1.26 / 87.0 | 2.63 / 93.6 |
| 256 | 1.31 / 37.5 | 1.65 / 37.1 | 1.09 / 36.2 | 3.08 / 96.7 | 2.76 / 90.5 | 2.50 / 96.0 |
| 512 | 2.30 / 35.9 | 2.08 / 35.1 | 1.95 / 36.0 | 5.02 / 92.0 | 4.20 / 84.3 | 4.91 / 88.5 |
| 1,024 | 3.79 / 36.8 | 4.56 / 38.4 | 4.27 / 38.9 | 9.70 / 95.6 | 8.99 / 91.0 | 8.79 / 88.5 |
| 2,048 | 7.06 / 39.5 | 8.01 / 43.2 | 6.67 / 38.6 | 17.8 / 95.0 | 19.2 / 95.0 | 17.3 / 95.1 |
| 4,096 | 14.1 / 42.2 | 15.1 / 43.4 | 14.7 / 44.6 | 36.7 / 116.7 | 36.4 / 111.1 | 35.5 / 113.9 |
| 8,192 | 33.9 / 55.8 | 31.6 / 52.9 | 34.5 / 58.5 | 87.6 / 126.4 | 86.7 / 131.0 | 85.3 / 131.2 |
| 16,384 | 91.1 / 72.1 | 88.8 / 73.0 | 89.5 / 74.2 | 209.8 / 147.7 | 211.5 / 147.8 | 209.9 / 146.8 |

Ollama's own prompt speed (direct, p50 tokens/s): 3b 252-320 up to 4k, 243
at 8k, 184 at 16k; 8b 105-117 up to 4k, 96 at 8k, 79 at 16k. A quadratic fit
of direct TTFT: 3b 0.80 s + 2.63 ms x n + 0.172 us x n^2; 8b 5.2 s + 7.71 ms
x n + 0.294 us x n^2 (the 8b intercept is pulled up by the order-effect
outliers at short prompts). The n^2 term, attention over the whole prompt, is
about half of the 3b TTFT at 16k (46 of 90 s).

### Gateway minus direct (TTFT, same length and round)

Median per length: 3b -1.04 to +1.36 s, 8b -2.11 to +2.01 s, with no length
where both gateway arms are consistently slower. At 128 tokens, where an
overhead would be largest relative to the total: 3b +0.05 s (bypass), +0.19 s
(cache); 8b -0.27 s, +0.39 s. The spread of single pairs is several seconds
(tens of seconds where the order effect hit). So: the gateway adds less than
this experiment can resolve, roughly under 0.2-0.5 s at short prompts and
under a few percent at long ones. A precise number would need many more
repeats or a fake backend (experiment 1 style). Graph:
`results/gateway_overhead.png`.

### Output sweep (TPOT p50 ms / end-to-end p50 s)

| model | prompt | 32 tokens | 128 | 512 | 1024 |
|---|---|---|---|---|---|
| 3b direct | 1k | 28.7 / 6.0 | 43.7 / 10.7 | 35.9 / 21.8 | 37.1 / 41.5 |
| 3b gateway | 1k | 37.7 / 7.0 | 42.2 / 10.0 | 35.8 / 21.4 | 40.4 / 45.8 |
| 3b direct | 8k | 52.5 / 33.8 | 63.5 / 44.8 | 63.2 / 76.1 | 58.0 / 98.3 |
| 3b gateway | 8k | 39.7 / 33.8 | 58.9 / 39.5 | 63.2 / 69.8 | 58.5 / 95.3 |
| 8b direct | 1k | 76.6 / 10.3 | 80.8 / 19.3 | 84.0 / 50.8 | 84.9 / 95.0 |
| 8b gateway | 1k | 84.8 / 13.6 | 90.1 / 20.1 | 86.3 / 53.2 | 86.0 / 98.0 |
| 8b direct | 8k | 148.4 / 90.4 | 132.3 / 103.7 | 112.7 / 149.0 | 103.3 / 192.6 |
| 8b gateway | 8k | 145.5 / 90.8 | 132.1 / 104.0 | 114.2 / 144.2 | 102.4 / 192.7 |

- The rule of thumb e2e = TTFT + n x TPOT holds to within the noise.
- TPOT does **not** rise with answer length up to 1,024 tokens: the context
  grows by 1k on top of a 1k or 8k prompt, a small change. On 8b with an 8k
  prompt it even falls (148 -> 103 ms); the slow first tokens just after a long
  prefill weigh more in a short answer. Prompt length matters for TPOT far
  more than answer length.
- No per-token gateway cost shows up: at 1,024 tokens, gateway and direct
  TPOT differ by 0.5-3.3 ms in both directions.
- Every request generated the tokens asked for except one 8b gateway run
  (1,010 of 1,024; the model stopped on its own).

### Drift and the order effect

- The 1k-token control request: 3b TTFT 2.6-4.4 s (one 8.6 s, right after a
  16k request), 8b 7.9-16.1 s; no trend over the runs, so no sign of thermal
  throttling getting worse over time.
- Requests right after a 16k request are slower: TTFT relative to the median
  of their cell, 3b median 1.16x (max 12.2x, n = 11), 8b median 4.0x (max
  15.6x, n = 12); all other requests median 1.00x (max 2.1x, n = 94 / 93). On
  8b most such cases follow a gateway request that had failed at 120 s while
  Ollama was still reading its 16k prompt, and the next request took 20-30 s
  longer than usual, consistent with Ollama still busy with the abandoned
  prompt. **An abandoned
  long prompt keeps the GPU busy after the client is gone.** The random order
  spreads these outliers over all arms, so they widen the ranges but do not
  favour one arm.

## Design decisions

- **Why one request at a time?** This is about the latency of one request
  vs its length, not throughput; concurrency is experiment 1 and 3.
- **Why a random tag at the start?** Ollama reuses the KV cache of a matching
  prefix. A unique first token forces a full prefill, which `prompt_eval_count`
  confirms.
- **Why the same `num_ctx` everywhere?** A different `num_ctx` reloads the
  model, which would add seconds to whichever arm came after a switch.
- **Why random words?** No copyrighted or private text; the content of a
  prompt does not change how fast it is read. It could change the answer
  length, which is why the answer length is fixed.
- **Why interleave arms in random order?** Drift and order effects (above)
  then affect all arms alike instead of biasing one.
- **Why paired differences for the overhead?** The same length in the same
  round shares the machine state; this removes part of the drift.

## Limitations

- One machine (M3, 16 GB), one quantisation per model, Ollama's llama.cpp
  runner; other runtimes (vLLM, SGLang) behave differently (experiment 3).
- 5 runs per cell; p95/p99 are the slowest run. The machine's noise (seconds
  at long prompts) hides any gateway overhead below that level.
- Other use of the machine during the runs was not controlled; it adds
  noise but cannot favour one arm, since the order was random.
- TPOT is measured at the client from chunk arrival times; for direct
  requests Ollama's own `eval_duration` is also recorded in the raw data.
- The quadratic fit is descriptive; the 8b fit is affected by outliers.
