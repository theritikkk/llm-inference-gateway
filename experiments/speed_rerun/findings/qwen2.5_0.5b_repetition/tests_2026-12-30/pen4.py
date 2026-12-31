import json, sys, asyncio, httpx, random, collections
URL="http://127.0.0.1:11435/api/chat"
corpus={r["id"]:r["prompt"] for r in map(json.loads, open(sys.argv[1]))}
def rep(t,n=6):
    w=t.split(); g=collections.Counter(tuple(w[i:i+n]) for i in range(len(w)-n)); return max(g.values(),default=0)
async def ask(c, pid, ns, pen, num):
    opts={"temperature":0,"num_predict":num}
    if pen=="r1.3": opts["repeat_penalty"]=1.3
    if pen=="f0.5": opts["frequency_penalty"]=0.5
    body={"model":"qwen2.5:0.5b","stream":True,"keep_alive":"10m","options":opts,
          "messages":[{"role":"system","content":f"You are concise. benchmark namespace: {ns}"},{"role":"user","content":corpus[pid]}]}
    text=""; done=None; err=None
    async with c.stream("POST",URL,json=body,timeout=600) as r:
        async for line in r.aiter_lines():
            if not line.strip(): continue
            o=json.loads(line)
            if "error" in o: err=o["error"]
            text+=(o.get("message") or {}).get("content","")
            if o.get("done"): done=o
    return {"pid":pid,"pen":pen,"num":num,"chars":len(text),"done_reason":done and done.get("done_reason"),"error":err,"rep6":rep(text),"text":text}
async def main():
    rng=random.Random(7)
    normal=rng.sample([k for k in corpus if k!="g26-p2"],20)
    loops=["g12-p3","g16-c","g09-c","g30-p3","g26-p3","g10-p2"]
    out=open(sys.argv[2],"w")
    async with httpx.AsyncClient() as c:
        for pen in (None,"r1.3","f0.5"):
            jobs=[("g26-p2",256)]*1+[(p,256) for p in normal]+[(p,1024) for p in loops]
            for k in range(0,len(jobs),4):
                rs=await asyncio.gather(*[ask(c,p,"pen",pen,n) for p,n in jobs[k:k+4]])
                for r in rs: out.write(json.dumps(r)+"\n")
            print("done pen",pen,flush=True)
asyncio.run(main())
