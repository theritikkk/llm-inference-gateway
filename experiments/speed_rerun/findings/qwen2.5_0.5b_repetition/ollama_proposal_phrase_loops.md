Title: llm: token repeat check misses phrase loops and cuts off requested repetition

### Problem

The repeat check in `llm/llama_server.go` aborts a completion when the same whitespace-trimmed token arrives more than 100 times in a row. That catches a model stuck on one token, but:

1. **Loops over a phrase are never caught.** Any change of token resets the counter, so a model repeating a phrase runs until `num_predict`. On 770 prompts from public datasets (medicine, law, finance, customer support, code, plus 20 that ask for repetition), qwen2.5:0.5b at temperature 0 looped 9 times; the check caught 1. Examples of what ran to the limit: "the myofibrils of" ×25, "* Competitive advantage" ×22, a whole numbered-list item repeated. In a larger benchmark, 137 of ~8,000 answers looped on phrases of 2 to 67 words and were never stopped. Details and a reproducible case: https://github.com/ollama/ollama/issues/20654#issuecomment-8256242851
2. **Asked-for repetition is cut off.** With qwen2.5:14b, `Write the chorus "la la la" 40 times.` needs 120 repeats and fails at 101 with `prediction aborted, token repeat limit reached`. The client gets an error instead of the answer it asked for.
3. **The abort is hard for clients to see.** It arrives as an `{"error": …}` line with HTTP 200 and no `done` message.

### Why it matters

A phrase loop costs the full `num_predict` budget in GPU time and returns a useless answer that looks successful (`done_reason: "length"`). Small models are the most affected, and they are the ones people run locally.

### Proposal

Keep the existing check, and add a phrase-level check on the generated text: abort (with the same error) when the tail of the output is one unit of up to N characters repeated at least R times, covering at least L characters. The single-token check could also count repeats against a longer span, so that a short requested repetition (e.g. 120 × "la") is not cut off. I'm happy to follow whatever shape and thresholds you prefer.

I've used this approach in a gateway in front of Ollama: units ≤120 chars repeated ≥8 times over ≥300 chars, plus 121–400-char units repeated ≥5 times over ≥600 chars (with digits normalised, to catch numbered lists). Replaying 51,557 saved answers, it found about 60 distinct loops. The only normally finished answers it flagged (4) were genuine verbatim repeats.

### How it would be tested

- Unit tests with synthetic token streams: a single-token loop (still caught as today), phrase loops of several lengths (caught), and normal text with lists and code (not caught).
- The reproducible cases from #20654, before and after the change.

Would you accept a PR along these lines? If so, I'll open one.
