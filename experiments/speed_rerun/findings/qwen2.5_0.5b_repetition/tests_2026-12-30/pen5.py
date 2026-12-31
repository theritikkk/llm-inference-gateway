import json, httpx, collections
P="Why is rejecting work early better than letting a queue grow?"
def ask(c, ns, extra, prompt=P):
    t="";err=None;dr=None
    with c.stream("POST","http://127.0.0.1:11435/api/chat",json={"model":"qwen2.5:0.5b","stream":True,"options":{"temperature":0,"num_predict":256,**extra},
        "messages":[{"role":"system","content":f"You are concise. benchmark namespace: {ns}"},{"role":"user","content":prompt}]}) as r:
        for l in r.iter_lines():
            if not l.strip(): continue
            o=json.loads(l); err=o.get("error",err); t+=(o.get("message") or {}).get("content",""); dr=o.get("done_reason",dr)
    w=t.lower().split(); share=(collections.Counter(w).most_common(1)[0][1]/len(w)) if w else 1
    good = err is None and share < 0.2 and len(t) > 200
    return good, err is None, round(share,2), len(t), t[:50]
variants={"frequency_penalty 0.5":{"frequency_penalty":0.5},"frequency_penalty 1.0":{"frequency_penalty":1.0},"repeat_penalty 1.3":{"repeat_penalty":1.3},
          "presence_penalty 1.0":{"presence_penalty":1.0},"temperature 0.7 (seed 1)":{"temperature":0.7,"seed":1},"line break":"nl"}
nss=["off-alone-0","off-alone-1","off-alone-2","off-c-0","off-c-2","off-c-3"]
with httpx.Client(timeout=300) as c:
    for name,extra in variants.items():
        res=[ask(c,ns,{} ,P+"\n") if extra=="nl" else ask(c,ns,extra) for ns in nss]
        print(f"{name}: good answer {sum(r[0] for r in res)}/6, no abort {sum(r[1] for r in res)}/6; samples {[r[2:] for r in res[:2]]}",flush=True)
