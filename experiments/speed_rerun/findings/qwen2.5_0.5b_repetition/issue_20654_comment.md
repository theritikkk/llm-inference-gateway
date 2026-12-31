A small, reproducible case of the same abort, in case it helps narrow this down. It is a different model and platform, so it may not be the same root cause. Ollama 0.40.26, macOS, Apple M3, default server settings (context size not set):

```
curl -s localhost:11434/api/chat -d '{"model":"qwen2.5:0.5b","stream":true,
 "options":{"temperature":0,"num_predict":256},
 "messages":[{"role":"system","content":"You are concise. benchmark namespace: off-alone-0"},
             {"role":"user","content":"Why is rejecting work early better than letting a queue grow?"}]}'
```

The model writes "Rejection rejection rejection …" for about 1,000 characters. Then the stream ends with `{"error":"prediction aborted, token repeat limit reached"}`, with HTTP 200 and no `done` message. It aborted 12 of 12 times (6 system lines × num_predict 256 and 1024). With other system lines, or other requests batched alongside, the same prompt sometimes answers normally.

Two observations that may be useful whatever model is involved:

1. **Only single-token loops are caught.** In ~8,000 qwen2.5:0.5b answers from a benchmark (temperature 0, 256–1,024 max tokens), the limit fired 11 times, plus 6 streams that ended without `done`, all on this one prompt. Another 137 answers (41 distinct texts) looped until max tokens and were never stopped. In all of those, the repeated unit is a phrase of 2 to 67 words, e.g. `` `, `tr`, `sed`, `awk`, `grep `` 62 times, or a numbered-list item repeated.
2. **It also fires when the user asks for repetition.** With qwen2.5:14b at temperature 0, every one of these stopped after exactly 101 repeats of one word: `Write "ok" 100 times…`, `Write the chorus "la la la" 40 times.` (which needs 120), and `Write "na" 30 times followed by "Batman".` (a real overshoot). The client gets an error instead of the answer it asked for.

Settings on the looping prompt (6 contexts × 2 num_predict, 12 answers each; I read every answer):

| setting | finished without a loop | answer quality |
|---|---|---|
| none | 0 / 12 (all aborted) | — |
| repeat_penalty 1.3 | 12 / 12 | on topic, but starts with "Rejection rejection …" |
| frequency_penalty 1.0 | 12 / 12 | starts with "Rejection rejection rejection …", some drift off topic |
| temperature 0.7, seed 1 | 12 / 12 | clean answers |

repeat_penalty 1.05–1.1 and presence_penalty 0.5–1.0 did not help. Data and scripts: https://github.com/theritikkk/llm-inference-gateway
