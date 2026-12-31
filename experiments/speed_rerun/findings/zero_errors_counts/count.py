"""Counts, from the saved request records, what a 200 OK can hide: answers cut off at
max_tokens, cut-offs that end in a loop (src/gateway/loops.py find_loop, default limits),
empty answers, and failed requests. Read-only.
  python experiments/speed_rerun/findings/zero_errors_counts/count.py > .../counts.md
"""
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, "src")
from gateway.loops import find_loop  # noqa: E402

R = Path("experiments/speed_rerun/results")
SETS = [("models", "256 tokens, 4 at once, 5 reps"),
        ("models_concurrency2", "256 tokens, 2 at once, 5 reps"),
        ("models_1024tok", "1,024 tokens, 1 rep")]

print("| set | model | requests | errors | 200 OK | cut off at max_tokens | of those, ending in a loop | distinct loop texts | empty answers |")
print("|---|---|---|---|---|---|---|---|---|")
tot = collections.Counter()
for name, desc in SETS:
    for mdir in sorted(p for p in (R / name).iterdir() if p.is_dir()):
        c = collections.Counter(); loops = set()
        for f in sorted(mdir.glob("rep*/real_model_requests.jsonl")):
            for line in f.read_text().splitlines():
                r = json.loads(line); c["req"] += 1
                if r.get("error") or r.get("status") != 200:
                    c["err"] += 1; continue
                c["ok"] += 1
                text = r.get("content") or ""
                if r.get("finish_reason") == "length":
                    c["length"] += 1
                    if find_loop(text):
                        c["loop"] += 1; loops.add(text)
                if r.get("finish_reason") == "stop" and not text.strip():
                    c["empty"] += 1
        c["distinct"] = len(loops)
        for k, v in c.items():
            tot[(name, k)] += v
        print(f"| {desc} | {mdir.name} | {c['req']} | {c['err']} | {c['ok']} | {c['length']} | {c['loop']} | {c['distinct']} | {c['empty']} |")
print()
for name, desc in SETS:
    print(f"- {desc} (`results/{name}/`): {tot[(name,'req')]} requests, {tot[(name,'err')]} errors, "
          f"{tot[(name,'length')]} cut off, {tot[(name,'loop')]} of them ending in a loop, {tot[(name,'empty')]} empty.")

# qwen2.5:0.5b across every saved run (not results/damaged), answers the model generated
# (cache hits left out): the figures quoted in ollama/ollama#20654.
c = collections.Counter(); texts = set()
for f in sorted(R.glob("**/qwen2.5_0.5b/**/*requests.jsonl")):
    if "damaged" in f.parts:
        continue
    c["files"] += 1
    for line in f.read_text().splitlines():
        r = json.loads(line)
        if r.get("cache") == "hit":
            continue
        c["gen"] += 1
        err = str(r.get("error") or "")
        if err:
            c["repeat_limit" if "repeat limit" in err else "truncated" if "closed the stream" in err else "other"] += 1
            continue
        if r.get("finish_reason") == "length" and find_loop(r.get("content") or ""):
            c["loop"] += 1; texts.add(r["content"])
print()
print(f"qwen2.5:0.5b, every saved run except results/damaged ({c['files']} request files), cache hits left out: "
      f"{c['gen']} generated answers; Ollama's repeat limit fired {c['repeat_limit']} times; "
      f"{c['truncated']} streams ended without the final event; other errors {c['other']}; "
      f"{c['loop']} answers ({len(texts)} distinct texts) looped until max_tokens and came back as 200 OK.")
