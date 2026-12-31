import httpx, json
P="Why is rejecting work early better than letting a queue grow?"
def body(ns, stream):
    return {"model":"qwen2.5:0.5b","stream":stream,"temperature":0,"max_tokens":256,
            "messages":[{"role":"system","content":f"You are concise. benchmark namespace: {ns}"},{"role":"user","content":P}]}
H={"authorization":"Bearer sk-dev-acme","x-gateway-cache-bypass":"1"}
with httpx.Client(base_url="http://127.0.0.1:8081",timeout=300) as c:
    for i in (1,2):
        with c.stream("POST","/v1/chat/completions",json=body("off-alone-0",True),headers=H) as r:
            raw="".join(r.iter_text())
        err=[l for l in raw.splitlines() if l.startswith("data: {\"error")]
        text="".join(json.loads(l[6:])["choices"][0]["delta"].get("content","") for l in raw.splitlines() if l.startswith("data: {\"id"))
        print(f"streamed try {i}: calls={r.headers.get('x-gateway-upstream-calls')} chars={len(text)} starts={text[:40]!r} error={err[0][6:120] if err else None}")
    r=c.post("/v1/chat/completions",json=body("off-alone-1",False),headers=H).json()
    print("not streamed (new context):", "calls", r.get("gateway",{}).get("upstream_calls"), "finish", r["choices"][0]["finish_reason"], repr(r["choices"][0]["message"]["content"][:50]))
    print([l for l in c.get("/metrics").text.splitlines() if l.startswith("gateway_repeat_loops_total")])
