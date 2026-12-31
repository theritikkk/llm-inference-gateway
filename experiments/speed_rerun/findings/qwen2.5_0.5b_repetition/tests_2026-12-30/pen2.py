import json, asyncio, httpx
P="Why is rejecting work early better than letting a queue grow?"
async def ask(c, ns, pen):
    opts={"temperature":0,"num_predict":256}
    if pen: opts["repeat_penalty"]=pen
    async with c.stream("POST","http://127.0.0.1:11435/api/chat",timeout=300,json={"model":"qwen2.5:0.5b","stream":True,"options":opts,
        "messages":[{"role":"system","content":f"You are concise. benchmark namespace: {ns}"},{"role":"user","content":P}]}) as r:
        t="";err=None;dr=None
        async for l in r.aiter_lines():
            if not l.strip(): continue
            o=json.loads(l); err=o.get("error",err); t+=(o.get("message") or {}).get("content",""); dr=o.get("done_reason",dr)
    return {"ns":ns,"pen":pen,"error":err,"done_reason":dr,"start":t[:45]}
async def main():
    async with httpx.AsyncClient() as c:
        for ns in ["off-alone-0","off-alone-1","off-alone-2","off-c-0","off-c-2","off-c-3"]:
            for pen in (None,1.05,1.1): print(json.dumps(await ask(c,ns,pen)),flush=True)
asyncio.run(main())
