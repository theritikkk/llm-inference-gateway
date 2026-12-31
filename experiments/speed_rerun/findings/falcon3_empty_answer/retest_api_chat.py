import json, sys, asyncio, httpx
URL="http://127.0.0.1:11435/api/chat"
Q="What kind of behavior changes justify fine-tuning an LLM?"
OTHERS=["Explain the tradeoffs of fine-tuning versus RAG for a domain-specific task.",
        "Why is fine-tuning a poor way to add fresh factual knowledge?",
        "When should I fine-tune a language model instead of using retrieval or prompting?"]
async def ask(c, prompt, ns):
    body={"model":"falcon3:7b","stream":True,"keep_alive":"10m",
          "options":{"temperature":0,"num_predict":256},
          "messages":[{"role":"system","content":f"You are concise. benchmark namespace: {ns}"},
                      {"role":"user","content":prompt}]}
    text=""; last={}
    async with c.stream("POST",URL,json=body,timeout=300) as r:
        async for line in r.aiter_lines():
            if not line: continue
            o=json.loads(line); text+=o.get("message",{}).get("content",""); last=o
    return {"len":len(text),"tokens":last.get("eval_count"),"done":last.get("done_reason"),"start":text[:50]}
async def main():
    out=[]
    async with httpx.AsyncClient() as c:
        await ask(c,"hi","warm")
        for variant,p in (("original",Q),("newline",Q+"\n")):
            for i in range(5):
                r=await ask(c,p,f"alone-{i}"); out.append((variant,"alone",i,r))
            for i in range(3):
                rs=await asyncio.gather(ask(c,p,f"conc-{i}"),*[ask(c,o,f"conc-{i}") for o in OTHERS])
                out.append((variant,"with3",i,rs[0]))
    for o in out: print(json.dumps(o))
asyncio.run(main())
