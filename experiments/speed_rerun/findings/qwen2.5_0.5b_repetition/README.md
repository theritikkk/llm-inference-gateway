# qwen2.5:0.5b falls into "rejection rejection ..." on one prompt

Kept for an article; found during the Low Power Mode-off re-run (2026-12-27).

## What happens

Prompt `g26-p2` from `bench/data/corpus.jsonl`:

> Why is rejecting work early better than letting a queue grow?

Sometimes qwen2.5:0.5b (Q4_K_M, Ollama) answers normally. Sometimes it repeats
the word " rejection" until Ollama ends the HTTP response **without its final
`done` message**, about 1–2 s in (~1,000 characters). The gateway reports
`upstream_error` / `stream_truncated` ("upstream closed the stream before the
final event"), with 0 completion tokens counted.

## Where it happened (temperature 0, max_tokens 256, 4 requests at once)

| runs | g26-p2 in the no-cache phase |
|---|---|
| original paper runs (Dec 2026, Low Power Mode on), reps 1–5 | degenerate in **all 5** |
| re-run, macOS 27.2.1, reps 1–5 (`results/old_macos_27.2.1`) | degenerate in **all 5** |
| re-run, macOS 27.3.1, reps 1, 2, 3, 5 | **normal**, identical text, 256 tokens, finish `length` |
| re-run, macOS 27.3.1, rep 4 (seed 20261214), twice | degenerate **both times** |

`first_run.json` and `rerun.json` here are the two failing request records
from macOS 27.3.1 rep 4 (the first was moved to `results/damaged/` by the
quarantine step before it was known to be a model behaviour).

## What this already shows

1. **Temperature 0 is not the same as deterministic.** The same prompt gives two
   different greedy outputs. What differs between runs is the seed (which only
   sets the order the benchmark sends prompts in), so it is what the prompt
   shares the GPU with: which other requests are in the same batch (Ollama runs
   4 slots) and which cached prefix the slot reuses (the server log shows
   `selected slot by LCP similarity`, reusing 33 cached tokens from another
   prompt). Different batch shapes give slightly different floating-point
   results, and a greedy decoder can flip onto another path. Rep 4's order
   reproduces the failure; the others do not.
2. **The macOS update changed which path is taken**: on 27.2.1 every run
   degenerated, on 27.3.1 only one order does.
3. **The gateway hides the reason.** Ollama ends the stream without `done`; if it
   sends an `{"error": ...}` line first, the adapter
   (`src/gateway/upstream/ollama.py`) skips it as a line without a message, so
   the client only sees a generic "truncated".

## To do after the timing runs (not during them: it would disturb the timings)

- Call Ollama directly with this prompt and save the raw stream: is there an
  `error` line, and what does it say?
- Same prompt alone (1 at a time) vs. with 3 other prompts, and with the prompt
  cache cold vs. warm: which one flips it?
- Possible fixes, to measure:
  - the gateway passes Ollama's error text through instead of "truncated";
  - the gateway detects a repetition loop (the same n-gram many times) and ends
    the answer cleanly with a clear reason, instead of a transport error;
  - a small `repeat_penalty` (1.05–1.1) or `frequency_penalty` for small models
    through the backend's `options`, checking it does not hurt normal answers.

## Tests, 2026-12-30 18:06-18:13 local (own Ollama 0.40.26 on :11435, /api/chat, temperature 0)
Scripts and raw outputs: `tests_2026-12-30/`.

1. **The raw stream ends with an error line:** `{"error":"prediction aborted, token repeat limit reached"}`
   after ~1,019 characters of " rejection". So Ollama itself detects the loop and aborts; the gateway's
   adapter skips that line and reports a generic `truncated`.
2. **Alone vs in parallel (256 tokens, benchmark-style system line):** loop 3/3 alone; 5/6 with 3 other
   prompts at once (one batch gave a normal answer). With the namespace "pen", the same prompt did not
   loop at all. As with falcon3, the exact context decides; batching can flip it.
3. **The 52 cut-offs at 1,024 tokens** (27 prompts): about 20 clearly loop (one 6-word phrase repeated
   20-142 times; no answer that ended on its own has more than 17), e.g. `-v -p 6379 -v -p 6379 ...`,
   `'mydata', 'mydata', ...`. The rest are long numbered lists that ran to the limit.
4. **Settings tried on the loop prompt (6 contexts that loop at baseline). CORRECTED below: "normal answer" here only meant "not aborted"; see "Correction".**

   | setting | normal answer |
   |---|---|
   | repeat_penalty 1.05 | 0/6 |
   | repeat_penalty 1.1 | 0/6 |
   | presence_penalty 0.5 | 0/6 |
   | line break after the question | 4/6 |
   | repeat_penalty 1.3 | 6/6 |
   | frequency_penalty 0.5 | 6/6 |
   | temperature 0.7 (seed 1) | 6/6 |

5. **A penalty for every request is not a free fix:** with repeat_penalty 1.05 or 1.1, 0 of 20 ordinary
   prompts gave the same answer as without (median text similarity 0.17 / 0.10), and more of them ran to
   the 256 limit (17 and 20 vs 15). Whether they got worse was not graded. 1.3 and frequency_penalty 0.5
   were not measured on ordinary prompts.

## Fix options (for the owner to choose; nothing built)
- A. Pass Ollama's error text through (`repeat_limit` instead of `truncated`). Small, clear.
- B. On that error, retry once with frequency_penalty 0.5 (or repeat_penalty 1.3), only for this request.
  Catch: the looping tokens are already streamed to the client when Ollama aborts (~1-2 s in), so a
  transparent retry needs the gateway to hold back the first tokens (e.g. ~32) and check them for
  repetition before sending: costs time to first token on every request. Without streaming it is easy.
- C. Remember the prompt (as for the blank answer) and send it with the penalty at once next time.

## The two settings that fixed the loop, on 20 ordinary prompts (2026-12-30 ~18:12, `pen4.py`, `pen4.jsonl`)
| setting | same answer as without | median text similarity | ran to the 256 limit (base 15) | errors |
|---|---|---|---|---|
| repeat_penalty 1.3 | 0/20 | 0.06 | 19 | 0 |
| frequency_penalty 0.5 | 0/20 | 0.19 | 17 | 0 |

Not graded. Reading a few by eye: with 1.3 some answers drift off the question (e.g. a made-up formula
for "p99 latency"); with frequency_penalty 0.5 they stay on topic (though a 0.5B model's facts are shaky
either way). On the 1,024-token loop prompts both cut the repetition (g12-p3, g30-p3 end on their own).
So: frequency_penalty 0.5, and only as a retry for a request that looped, never for every request.

## Correction (2026-12-30 ~23:45): "not aborted" is not "a good answer"
The table in point 4 counted a try as fixed when Ollama did not abort it (`pen3.py` checks only the
error). Checked again with the text itself (`pen5.py`: good = no abort, longer than 200 characters,
and no word above 20 % of the words):

| setting | not aborted | good answer | what it looks like |
|---|---|---|---|
| frequency_penalty 0.5 | 6/6 | **0/6** | "Rejection rejection rejection ..." for 110 characters, then stop |
| frequency_penalty 1.0 | 6/6 | 6/6 | starts "Rejection rejection rejection is a common practice..." |
| repeat_penalty 1.3 | 6/6 | 6/6 | starts "Rejection rejection works well when..." |
| presence_penalty 1.0 | 0/6 | 0/6 | loop, aborted |
| **temperature 0.7 (seed 1)** | 6/6 | **6/6** | "rejecting work early is generally considered a more..." |
| line break after the question | 4/6 | 4/6 | |

So frequency_penalty 0.5 (first built into the fix) only shortens the loop. The fix now retries a
looping prompt **sampled at temperature 0.7 with seed 1** (unless the client set a higher temperature or
its own seed). Through the gateway (`gwtest.py`, `gwtest2.txt`): streamed, the first request loops and is
reported as `stream_repeat_limit`; the same request again is answered properly ("Benchmarks comparing
rejection times..."), 1 call; not streamed, the gateway retries at once: 2 calls, a proper answer.

## The on/off runs (run.sh stage 7, 2026-12-30 22:38-23:34) did not exercise the memo
qwen2.5:0.5b, 256 tokens x6 (rep 4's seed) and 1,024 x4, loop handling on/off alternating. Each run: 1 error
(g26-p2 in the no-cache phase, now reported as `stream_repeat_limit` in all ten, because passing the error
through is not switched off); the cold and repeat phases answered g26-p2 normally in all ten, on or off.
The loop only happens under the no-cache phase's label ("off-..."), and the benchmark never sends that exact
request twice, so the remembered-prompt path had nothing to do. These runs used the frequency-penalty
version; they show no harm (0 other errors; no-cache wall time on 82-104 s vs off 102-104 s at 256 tokens;
1,024: on 254/207 s, off 205/199 s), not a benefit. The benefit is shown by the targeted gateway test above.
