import json, asyncio, httpx
P="Why is rejecting work early better than letting a queue grow?"
async def ask(c, ns, extra):
    opts={"temperature":0,"num_predict":256,**extra}
    async with c.stream("POST","http://127.0.0.1:11435/api/chat",timeout=300,json={"model":"qwen2.5:0.5b","stream":True,"options":opts,
        "messages":[{"role":"system","content":f"You are concise. benchmark namespace: {ns}"},{"role":"user","content":P}]}) as r:
        t="";err=None
        async for l in r.aiter_lines():
            if not l.strip(): continue
            o=json.loads(l); err=o.get("error",err); t+=(o.get("message") or {}).get("content","")
    return err is None
async def main():
    variants={"repeat_penalty 1.3":{"repeat_penalty":1.3},"frequency_penalty 0.5":{"frequency_penalty":0.5},
              "presence_penalty 0.5":{"presence_penalty":0.5},"temperature 0.7 (seed 1)":{"temperature":0.7,"seed":1},
              "line break after question":None}
    nss=["off-alone-0","off-alone-1","off-alone-2","off-c-0","off-c-2","off-c-3"]
    async with httpx.AsyncClient() as c:
        for name,extra in variants.items():
            ok=0
            for ns in nss:
                if extra is None:
                    global P; p0=P; P=p0+"\n"; ok+=await ask(c,ns,{}); P=p0
                else: ok+=await ask(c,ns,extra)
            print(f"{name}: normal answer {ok}/{len(nss)}",flush=True)
asyncio.run(main())
