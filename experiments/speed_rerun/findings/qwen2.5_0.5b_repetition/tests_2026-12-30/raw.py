import json, sys, asyncio, httpx, random
URL="http://127.0.0.1:11435/api/chat"
P="Why is rejecting work early better than letting a queue grow?"
corpus=[json.loads(l) for l in open(sys.argv[1])]
others=[r["prompt"] for r in corpus if r["id"]!="g26-p2"]
async def ask(c, prompt, ns, opts=None, raw_out=None):
    body={"model":"qwen2.5:0.5b","stream":True,"keep_alive":"10m",
          "options":{"temperature":0,"num_predict":256,**(opts or {})},
          "messages":[{"role":"system","content":f"You are concise. benchmark namespace: {ns}"},
                      {"role":"user","content":prompt}]}
    text=""; lines=[]; done=None; err=None
    try:
        async with c.stream("POST",URL,json=body,timeout=300) as r:
            async for line in r.aiter_lines():
                if not line.strip(): continue
                lines.append(line); o=json.loads(line)
                if "error" in o: err=o["error"]
                text+=(o.get("message") or {}).get("content","")
                if o.get("done"): done=o
    except Exception as e: err=f"{type(e).__name__}: {e}"
    if raw_out is not None: raw_out.extend(lines[-3:])
    words=text.split(); top=max((words.count(w) for w in set(words)),default=0)
    return {"chars":len(text),"done":bool(done),"done_reason":done and done.get("done_reason"),
            "eval_count":done and done.get("eval_count"),"error":err,"top_word_share":round(top/max(1,len(words)),2),"start":text[:60],"end":text[-40:]}
async def main():
    mode=sys.argv[2]; rng=random.Random(20261214)
    async with httpx.AsyncClient() as c:
        await ask(c,"hi","warm")
        if mode=="alone":
            for i in range(3):
                raw=[]; r=await ask(c,P,f"off-alone-{i}",raw_out=raw); print(json.dumps({"mode":"alone","i":i,**r})); print("  raw tail:",raw[-2:][:2] if r["error"] or not r["done"] else "")
        if mode=="with3":
            for i in range(6):
                pick=rng.sample(others,3); raw=[]
                rs=await asyncio.gather(ask(c,P,f"off-c-{i}",raw_out=raw),*[ask(c,o,f"off-c-{i}") for o in pick])
                print(json.dumps({"mode":"with3","i":i,**rs[0]}))
                if rs[0]["error"] or not rs[0]["done"]: print("  raw tail:",[l[:200] for l in raw[-2:]])
asyncio.run(main())
