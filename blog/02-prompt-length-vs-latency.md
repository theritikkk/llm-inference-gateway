---
title: "Prompt length vs latency on a laptop, and two bugs my gateway was hiding"
description: "Time to first token and time per output token from 128 to 16,384 prompt tokens on llama3.2:3b and llama3.1:8b with Ollama, direct and through my gateway."
date: 2026-12-23
tags: [llm, inference, ollama, latency, benchmarking]
---

# Prompt length vs latency on a laptop, and two bugs my gateway was hiding

How much slower does a local model get as the prompt grows? And does putting a
gateway in front of it (auth, rate limiting, a semantic cache) cost anything
you can measure?

I measured both on a MacBook with Ollama, from 128 to 16,384 prompt tokens.
Before I could get a single trustworthy number, I found two bugs in my own
gateway and two traps in the environment. Those turned out to be the most
useful part.

## The setup

- **Machine:** Apple M3, 16 GB, on the charger.
- **Models:** `llama3.2:3b` and `llama3.1:8b` on Ollama 0.40.21, with Ollama's
  default quantisation.
- **Ollama:** started fresh for each model, one request at a time
  (`OLLAMA_NUM_PARALLEL=1`), and a 20,480-token context on every request.
- **Three ways to call:**
  1. directly to Ollama;
  2. through the gateway with the cache bypassed;
  3. through the gateway with the cache on (always a miss).
- **Prompts:** random common English words plus a fixed instruction, at
  8 lengths from 128 to 16k tokens. Each prompt starts with a random tag, so
  Ollama cannot reuse work from an earlier prompt. Ollama's own token count
  was checked on every request (all within 0.1 % of the target).
- **Answers:** 128 tokens, temperature 0, fixed seed.
- **Repeats:** 5 rounds, each with all 24 (length, call) combinations in random
  order, so drift hits every call path equally.

Two numbers per request:

- **TTFT (time to first token):** dominated by reading the prompt ("prefill").
- **TPOT (time per output token):** the speed of generating the answer.

## Trap 1: Low Power Mode

My first smoke test was about **3x too slow**: 82-117 ms per token, and 70 s to
the first token for an 8k prompt on the 3b model. macOS **Low Power Mode** was
on. It throttles the chip even when plugged in. With it off: 25-35 ms per token,
and 24 s for the 8k prompt.

Lesson: check `pmset -g | grep lowpowermode` before any timing run. My runner
now refuses to start when it is on. Docker's Kubernetes VM was also using
8 GB of RAM and half a CPU in the background, so I closed it too.

## Trap 2: Ollama remembers your prompts

When I repeated a test with the same random seed, a 1,023-token prompt was
"processed" in **0.04 s**. Ollama had kept the earlier identical prompt in its
cache. Every run now uses its own seed, Ollama restarts for each model, and the
analysis flags any request processed suspiciously fast (none were, in the
final data).

## Bug 1: the gateway silently cut long prompts

The gateway never told Ollama what context size to use, so Ollama used its
default: **4,096 tokens**. A prompt of about 14,000 tokens was read as
**2,050 tokens** and answered anyway. No error, no warning.

So every "long prompt" through the gateway was really a short one. The fix is a
per-backend option the gateway passes to Ollama:

```json
{ "kind": "ollama", "options": { "num_ctx": 20480 } }
```

Every caller of the same model must use the same value. Otherwise Ollama
reloads the model, which adds seconds to whoever comes next.

## Bug 2: reading a long prompt was treated as a stall

On the 8b model, **all 10 requests with a 16k prompt failed through the gateway
after 120 s**, while direct calls worked (they take about 210 s).

Ollama sends nothing while it reads the prompt. The gateway's
"no data for N seconds = stalled" timer was the HTTP client's read timeout. It
fired before the gateway's own, much longer, first-token limit could. Raising
the first-token limit did nothing.

Now the two waits have separate limits:

- **waiting for the first token:** `first_token_timeout_s`;
- **gaps between tokens after that:** `stream_idle_timeout_s`.

A re-run of the 16k cases went **15/15**. If you run long prompts on local
models, raise `first_token_timeout_s` (the default 30 s is for fast-failing
hosted APIs).

## Results

![Time to first token vs prompt length](img/ttft_vs_prompt.png)

Median of 5, time to first token / time per output token:

| prompt tokens | 3b direct | 3b via gateway | 8b direct | 8b via gateway |
|---|---|---|---|---|
| 128 | 0.5 s / 35 ms | 0.5 s / 33 ms | 2.0 s / 97 ms | 1.3 s / 87 ms |
| 1,024 | 3.8 s / 37 ms | 4.6 s / 38 ms | 9.7 s / 96 ms | 9.0 s / 91 ms |
| 4,096 | 14 s / 42 ms | 15 s / 43 ms | 37 s / 117 ms | 36 s / 111 ms |
| 16,384 | **91 s / 72 ms** | 89 s / 73 ms | **210 s / 148 ms** | 211 s / 148 ms |

### 1. Prompt length dominates the first token

From 128 to 16k tokens, the first token gets about 180x slower on 3b and
100x slower on 8b. It also grows **faster than linearly**:

- Ollama's prompt speed drops from about 290 to 184 tokens/s (3b) and from
  about 113 to 79 tokens/s (8b) at 16k.
- A quadratic fit of the 3b data attributes about half of the 16k wait (46 of
  90 s) to the n² term: attention looks at the whole prompt for every new token.

### 2. Long prompts slow every output token too

![Time per output token vs prompt length](img/tpot_vs_prompt.png)

TPOT doubles on 3b (35 to 72 ms) and rises 1.5x on 8b (97 to 148 ms) between
128 and 16k prompt tokens. Every generated token attends to the whole prompt,
so a long prompt is paid for on every token, not just once.

### 3. Answer length barely matters

I also varied the answer length (32 to 1,024 tokens) at 1k and 8k prompts.

![Time per output token vs answer length](img/output_sweep_tpot.png)

- Time per token does not grow with answer length up to 1,024 tokens. Adding
  1k tokens to a 1k or 8k context is a small change; the prompt is what
  matters. On 8b with an 8k prompt it even falls (148 ms at 32 tokens, 103 ms
  at 1,024): the slow first tokens just after a long prompt weigh more in a
  short answer.
- **Total time ≈ time to first token + tokens × time per token** holds. Example:
  8b, 8k prompt, 1,024 tokens. 87.6 s + 1,023 × 103 ms ≈ 193 s, measured
  192.6 s.

### 4. The gateway's own cost is too small to measure here

![Gateway minus direct](img/gateway_overhead.png)

I compared each gateway request with the direct request of the same length in
the same round. The median difference is **between -2.1 and +2.0 s at every
length**, with no consistent sign, cache on or off. At 128 tokens, where an
overhead would matter most: +0.05 s and +0.19 s on 3b.

The honest conclusion: **the gateway costs less than this setup can resolve**,
roughly under 0.2-0.5 s on short prompts and a few percent on long ones. The
machine's own noise is seconds at long prompts. To pin it down exactly, use a
fake backend with a fixed speed (as in my overload experiment), not a real model.

### 5. An abandoned long prompt keeps the GPU busy

Requests that came right after a 16k-token request were slower: a median of
1.16x on 3b, and **4.0x on 8b (up to 15x)**. On 8b, most of these followed one
of the failed 16k gateway requests. The gateway gave up at 120 s, but the next
request still waited 20-30 s longer than usual, consistent with Ollama still
busy on the abandoned prompt.

**Cancelling a request does not instantly free the GPU.** This matters for
gateways with timeouts and retries: a retry may queue behind the very work it
abandoned.

## Takeaways

- **Prompt length is the latency budget.** Every doubling of the prompt costs
  more than double at long lengths, and it slows every output token too.
- **Check that long prompts actually arrive.** Without `num_ctx`, Ollama cut my
  prompts to 4,096 tokens without a word. Compare `prompt_eval_count` with what
  you sent.
- **Separate first-token and idle timeouts.** A model reading a long prompt is
  silent, not stalled.
- **Control the machine before you measure it:** Low Power Mode, background
  VMs, and caches that remember your test prompts.
- **Randomise order and pair comparisons**, or drift and order effects will
  pass for real differences.

## Limitations

- One laptop, one quantisation per model, Ollama's llama.cpp runner. Server
  runtimes like vLLM or SGLang behave differently (that is my next experiment).
- 5 runs per cell. With 5 runs, p95 and p99 are simply the slowest run.
- I did not control other use of the machine during the runs. The random order
  means noise cannot favour one call path, but it widens the ranges.
- TPOT is measured at the client from chunk arrival times. Ollama's own timings
  are kept in the raw data for direct requests.

All scripts, raw data, exact commands, versions and seeds are in the
repository under `experiments/prompt_length/`.
