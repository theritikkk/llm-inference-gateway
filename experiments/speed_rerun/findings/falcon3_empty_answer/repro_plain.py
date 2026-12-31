import json, httpx
Q="What kind of behavior changes justify fine-tuning an LLM?"
def ask(model, msgs):
    r=httpx.post("http://127.0.0.1:11435/api/chat",timeout=600,json={"model":model,"stream":False,
       "options":{"temperature":0,"num_predict":256},"messages":msgs}).json()
    return {"model":model,"system":len(msgs)>1,"chars":len(r["message"]["content"]),"tokens":r.get("eval_count"),
            "done_reason":r.get("done_reason"),"start":r["message"]["content"][:60]}
for model in ["falcon3-fixed:10b"]:
    for sysmsg in (False,True):
        msgs=([{"role":"system","content":"You are concise."}] if sysmsg else [])+[{"role":"user","content":Q}]
        for i in range(3): print(json.dumps(ask(model,msgs)),flush=True)
