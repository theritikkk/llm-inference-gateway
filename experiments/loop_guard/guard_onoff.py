"""Loop guard on vs off through the gateway: the same prompts, temperature 0,
cache bypassed. Reports, per pass, how many answers were stopped as loops,
whether answers that were not stopped are identical in both passes, and time.
  python guard_onoff.py <out.json> <label> [concurrency] [prompts.jsonl]
Prompts: the benchmark corpus (first 40) + repeat_prompts.txt (asked-for repetition)."""
import asyncio, json, sys, time
from pathlib import Path
import httpx
HERE = Path(__file__).resolve().parent
corpus = [json.loads(l)["prompt"] for l in open(HERE.parents[1] / "bench/data/corpus.jsonl")][:40]
asked = [l.strip() for l in open(HERE / "repeat_prompts.txt") if l.strip()]
PROMPTS = [("corpus", p) for p in corpus] + [("asked", p) for p in asked]
out, label = Path(sys.argv[1]), sys.argv[2]
conc = int(sys.argv[3]) if len(sys.argv) > 3 else 2
if len(sys.argv) > 4:  # a prompt file (jsonl with domain/prompt), e.g. data/domain_prompts.jsonl
    PROMPTS = [(r["domain"], r["prompt"]) for r in map(json.loads, open(sys.argv[4]))]
H = {"authorization": "Bearer sk-dev-acme", "x-gateway-cache-bypass": "1"}
async def one(c, sem, i, kind, p):
    async with sem:
        t0 = time.perf_counter()
        body = {"model": "local", "stream": True, "temperature": 0, "max_tokens": 256,
                "messages": [{"role": "system", "content": "You are concise."}, {"role": "user", "content": p}]}
        text, err, fin = "", None, None
        async with c.stream("POST", "/v1/chat/completions", json=body, headers=H) as r:
            async for line in r.aiter_lines():
                if not line.startswith("data: {"): continue
                o = json.loads(line[6:])
                if "error" in o: err = o["error"].get("code"); continue
                for ch in o.get("choices", []):
                    text += (ch.get("delta") or {}).get("content") or ""
                    fin = ch.get("finish_reason") or fin
        return {"i": i, "kind": kind, "prompt": p, "content": text, "error": err, "finish": fin,
                "s": round(time.perf_counter() - t0, 2)}
async def main():
    sem = asyncio.Semaphore(conc)
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8081", timeout=600) as c:
        t0 = time.perf_counter()
        rows = await asyncio.gather(*(one(c, sem, i, k, p) for i, (k, p) in enumerate(PROMPTS)))
        wall = time.perf_counter() - t0
    out.write_text(json.dumps({"label": label, "wall_s": round(wall, 1), "rows": rows}, indent=1))
    print(label, "wall", round(wall, 1), "stopped", sum(r["error"] == "stream_repeat_limit" for r in rows),
          "other errors", sum(bool(r["error"]) and r["error"] != "stream_repeat_limit" for r in rows))
asyncio.run(main())
