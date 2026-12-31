# falcon3:7b returns an empty answer to one prompt

Status: found 2026-12-29 from the saved request records (read-only). Not yet investigated live.

## What the records show
- Prompt g22-p3: "What kind of behavior changes justify fine-tuning an LLM?"
- falcon3:7b answers with completion_tokens = 4, finish_reason = "stop", content = "" (empty, not whitespace).
- Speed re-run (Dec 2026): every phase of every rep, 3 of 480 requests per run (0.6%), also at max_tokens 1024.
- Original paper runs: 11 of 15 empty; cache_off gave a full answer in reps 1-4.
- No other model, no other prompt.
- Counted as a successful request (HTTP 200, no error). Never stored in or served from the cache.
- The gateway sends the same upstream request with or without the cache.

## Plan (agreed with the owner)
After all speed re-runs finish:
1. The same prompt directly to Ollama: the raw 4 tokens.
2. Alone vs with 3 other requests at once, several times each (batching hypothesis).
3. Gateway vs direct (does the gateway drop text?).
4. Show the owner the fix design before writing code: treat 200-but-empty as a failure
   (never cache, flag, retry at most once with a changed setting, remember bad model+prompt
   pairs and go to fallback, count per model).
5. Unit tests with a fake upstream; a targeted real test.
6. Owner chose: after the fix, re-run falcon3:7b with 5 reps at 256 tokens (~5 h) plus 1 run at 1024 tokens (~1 h), matching the "before" runs.

## Step 1: cause (owner's finding, 2026-12-29)
The 4 raw tokens are `<|assistant|>`, which is a stop word in Ollama's settings for falcon3:7b.
Ollama's template puts no line break between the last user message and `<|assistant|>`
(`{{ .Content }}...<|assistant|>`), so the model sees "...an LLM?<|assistant|>" and on this
prompt generates `<|assistant|>` itself; Ollama stops on it and returns empty text.
Template checked on Ollama 0.40.26 (`/api/show`): stops are <|system|>, <|user|>, <|end|>, <|assistant|>.

## Retest through /api/chat (the gateway's upstream path), 2026-12-29 23:3x local
`retest_api_chat.py`, own Ollama on :11435, template unchanged, temperature 0, num_predict 256,
same system message shape as the benchmark. Output: `retest_api_chat_2026-12-29.jsonl`.

| variant | alone (5) | with 3 other prompts at once (3) |
|---|---|---|
| original prompt | 5/5 empty (4 tokens, stop) | 3/3 empty |
| prompt + "\n" | 0/5 empty (256 tokens, length) | 0/3 empty |

- The line break fixes it in 8/8 tries.
- Running alone or alongside 3 others made no difference here, so batching is not the cause in this test.
- Possible explanation for December's cache_off full answers (not tested): the system message
  carries a per-run namespace, so the exact prompt differs between runs and phases.

## Step 2: plain reproduction, 7B and 10B, 2026-12-30 00:2x local
`repro_plain.py`, own Ollama 0.40.26 on :11435, /api/chat, temperature 0, num_predict 256, 3 tries each
(identical every time). "fixed" = the same model with one line break added before `<|assistant|>`
in the template (`Modelfile.falcon3-fixed-*`); the original falcon3:7b / falcon3:10b are unchanged.
Output: `repro_plain_2026-12-30.jsonl`.

| model | user message only | + system "You are concise." |
|---|---|---|
| falcon3:7b | full answer (256 tok, length) | **blank** (4 tok, stop) |
| falcon3-fixed:7b | full answer | full answer (47 tok, stop) |
| falcon3:10b | **blank** (4 tok, stop) | **blank** |
| falcon3-fixed:10b | full answer | full answer |

- On 10B, the plain question alone is blank: the minimal reproduction for ollama/ollama#8157.
  Also blank with no num_predict:
  `curl -s http://127.0.0.1:11434/api/chat -d '{"model":"falcon3:10b","stream":false,"options":{"temperature":0},"messages":[{"role":"user","content":"What kind of behavior changes justify fine-tuning an LLM?"}]}'`
  returns content "" with eval_count 4, done_reason "stop".
- On 7B, whether it goes blank depends on the context (here: the system line). That is consistent with
  December's runs differing by phase (the benchmark's system line carries a per-run namespace), not proven.
- The one-line template fix removes the blank answer in every case tested (12/12).

## Step 3: the gateway fix (commit 353015a, branch fix/blank-answer-retry)
A blank answer (finish "stop", no text, no tool call) is caught in the router before any byte is
sent to the client, and asked once more on the same slot with "\n" after the last user message.
A prompt that needed it is remembered (bounded LRU, 4096) and sent in the changed form at once.
A second blank is a `blank_answer` error: falls over to the next backend, does not count against
the circuit. `x-gateway-upstream-calls` counts the extra call; `gateway_blank_answers_total`
counts outcomes. `GATEWAY_BLANK_ANSWER_RETRY=0` restores the old pass-through.
Tests: tests/test_blank_answer.py (9), full suite 413 passed.

Real test through the gateway (own Ollama :11435 + gateway :8081, falcon3:7b, 2026-12-30 ~01:00 local),
the benchmark's system line with run-style namespaces, cache bypassed:
- first request per namespace: upstream_calls 2, a full answer (1,166-1,183 chars);
- the same request again: upstream_calls 1 (remembered), the same full answer.
- With the cache on: also 2 then 1 calls; both cache "miss", because 256-token answers end at the
  limit ("length") and the gateway only stores answers that finished on their own.
- Note: with the namespace "gwtest" the same prompt did not come back blank at all (1 call),
  more evidence that on 7B the blank depends on the exact context.

## Step 4: falcon3:7b re-run after the fix (2026-12-30 00:40-06:00 local)
Same seeds, settings, macOS 27.3.1 and Ollama 0.40.26 as the "before" runs (Dec 26 / Dec 29).
Results: results/models_after_blank_fix/ and results/models_1024tok_after_blank_fix/ (untracked, like all results).

- 256 tokens x5: 2,400 requests, 0 errors, **0 blank answers** (before: 15 blank, 3 per run).
- 1,024 tokens x1: 480 requests, 0 errors, 0 blank (before: 3 blank).
- Prompt g22-p3 in every 256-token rep: cache_off 2 calls, cold 2 calls, repeat 1 call (remembered).
  At 1,024 tokens: 2, 2, then 0 (a cache hit: that answer ended on its own, so it was stored).
- Cost of the retry: 1 extra upstream call per blank prompt, the first time only (+1 per phase
  namespace here, since each phase's system line differs). TTFT of that request 1.1-1.6 s vs a
  median of ~0.56 s for the others in cache_off.

Per-phase means over reps [min-max] (ms, s), from real_model.json:
```
== 256 x5
cache_off before ttft50 614 [568-646] e2e50 31902 [31356-32425] wall 1227 [1193-1264] calls [160, 160, 160, 160, 160] tok/s 31.7 err 0
cache_off after  ttft50 564 [532-590] e2e50 28522 [27505-28961] wall 1091 [1007-1122] calls [161, 161, 161, 161, 161] tok/s 35.7 err 0
cold      before ttft50 587 [545-624] e2e50 31873 [31404-32481] wall 1199 [1163-1220] calls [154, 157, 156, 157, 151] tok/s 32.2 err 0
cold      after  ttft50 572 [537-601] e2e50 28672 [28335-28964] wall 1081 [1040-1109] calls [153, 158, 156, 158, 153] tok/s 36.0 err 0
repeat    before ttft50 834 [685-981] e2e50 31520 [31235-32050] wall 1072 [1039-1092] calls [137, 138, 136, 134, 133] tok/s 35.4 err 0
repeat    after  ttft50 866 [509-983] e2e50 28292 [28112-28504] wall 964 [955-988] calls [132, 137, 136, 134, 134] tok/s 39.8 err 0
== 1024 x1
cache_off before ttft50 483 [483-483] e2e50 44678 [44678-44678] wall 1841 [1841-1841] calls [160] tok/s 37.5 err 0
cache_off after  ttft50 514 [514-514] e2e50 46584 [46584-46584] wall 1903 [1903-1903] calls [161] tok/s 35.9 err 0
cold      before ttft50 472 [472-472] e2e50 45294 [45294-45294] wall 1530 [1530-1530] calls [118] tok/s 46.3 err 0
cold      after  ttft50 460 [460-460] e2e50 44504 [44504-44504] wall 1488 [1488-1488] calls [119] tok/s 48.6 err 0
repeat    before ttft50 5 [5-5] e2e50 12 [12-12] wall 72 [72-72] calls [2] tok/s 986.7 err 0
repeat    after  ttft50 5 [5-5] e2e50 11 [11-11] wall 70 [70-70] calls [1] tok/s 1030.7 err 0
```
**Do not read the 256-token speed difference as an effect of the fix.** After is ~10-12 % faster in
every phase (e2e p50 ~31.9 s -> ~28.5 s, throughput 31.7 -> 35.7 tok/s in cache_off), but the fix
changes 1 request of 160 per phase and only adds work. Both sets ran on the same OS, Ollama and
settings, days apart; machine.log shows nothing that explains it. The cause is unknown (machine
state between runs). The 1,024-token single runs move both ways (-4 % / +5 %), within run-to-run noise.
What the re-run does show: no errors, no blank answers, and the expected number of extra calls.

## Step 5: the December puzzle, the run label (2026-12-30 ~18:20 local, `labels_test.py`)
The benchmark's system line is "You are concise. benchmark namespace: <label>", where the label is
`off-<UTC timestamp>` in the no-cache phase and `real-<UTC timestamp>` in the cold and repeat phases.
40 random December timestamps, each with both prefixes, falcon3:7b alone, temperature 0, 256 tokens:

| label | blank |
|---|---|
| `off-<timestamp>` | 28 of 40 (70 %) |
| `real-<timestamp>` | 40 of 40 (100 %) |

This matches December exactly: the no-cache phase ("off-") got a full answer in 4 of 5 runs, the cold and
repeat phases ("real-") were blank in 10 of 10. In the speed re-run all phases were blank, which "off-"
gives 70 % of the time. So the label in the system line, not batching or the cache, decides; the
underlying cause is still the template (the fixed template answers in every case tested).

## Step 6: fix on/off/on/off on one day (2026-12-30 18:20-21:39 local, run.sh stage 5)
falcon3:7b, 256 tokens, 4 at once, seed 20261211 in all four, a fresh Ollama each.
Results: results/models_onoff_{1_on,2_off,3_on,4_off}/ (untracked).

| run | blank | upstream calls (off/cold/repeat) | wall s (off/cold/repeat) | e2e p50 ms (off) | tok/s (off) |
|---|---|---|---|---|---|
| 1 on  | 0 | 161 / 153 / 131 | 1007 / 992 / 904 | 26,966 | 39.0 |
| 2 off | 3 | 160 / 152 / 130 | 1068 / 1013 / 923 | 27,845 | 35.9 |
| 3 on  | 0 | 161 / 154 / 132 | 1087 / 1029 / 908 | 28,020 | 35.7 |
| 4 off | 3 | 160 / 151 / 128 | 1054 / 1011 / 890 | 27,643 | 36.7 |

0 errors in all four. Mean wall time, on vs off: cache_off -1.3 %, cold -0.2 %, repeat 0.0 %; the two
"off" runs fall between the two "on" runs in cache_off. **The fix has no measurable speed cost.**
The ~11 % gap in step 4 was day-to-day drift: today's runs (on and off) all sit near the step-4 "after"
runs (~1,000-1,090 s cache_off), and the Dec 26 "before" runs were slower (1,193-1,264 s).
Repeat-phase TTFT p50 varies a lot run to run (490-952 ms here; 685-981 ms in the Dec runs) and is
not read as an effect.

## Same test on a Kaggle Tesla T4 (CUDA), 2026-12-31

Raw data and the notebook's own summary: `kaggle_t4_2026-12-31/` (`counts.md`, `rows.jsonl`).
Ollama 0.40.26, Tesla T4 (driver 580.178.04), every layer on the GPU, same 3,200 requests per
model as the Mac night run (12,800 in all, 0 failed requests).

| | 1b | 3b | 7b | 10b |
|---|---|---|---|---|
| shipped template: empty answers (T4) | 66 / 2,060 | 1,089 / 2,060 | 21 / 2,060 | 573 / 2,060 |
| with the line break (fixed template, or typed by the user) | 0 / 1,140 | 0 / 1,140 | 0 / 1,140 | 0 / 1,140 |

- Empty in all: 1,749 on the T4 vs 1,713 on the Mac; 1,691 of them with the known pattern (4 tokens, then stop).
- Per test, the T4 counts are within a few of the Mac counts (see `counts.md`), so the bug is not
  Metal-specific: it is the template, on both backends.
- With the line break: 0 of 4,560 empty on the T4, as on the Mac.
