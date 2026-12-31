import json, httpx, random, datetime as dt, collections
Q="What kind of behavior changes justify fine-tuning an LLM?"
rng=random.Random(20261230)
def ts():
    t=dt.datetime(2026,12,1,tzinfo=dt.UTC)+dt.timedelta(seconds=rng.randrange(0,30*86400))
    return t.strftime("%Y%m%dT%H%M%SZ")
stamps=[ts() for _ in range(40)]
res=collections.Counter(); rows=[]
with httpx.Client(timeout=600) as c:
    c.post("http://127.0.0.1:11435/api/chat",json={"model":"falcon3:7b","stream":False,"messages":[{"role":"user","content":"hi"}],"options":{"num_predict":4}})
    for s in stamps:
        for pre in ("off","real"):
            ns=f"{pre}-{s}"
            r=c.post("http://127.0.0.1:11435/api/chat",json={"model":"falcon3:7b","stream":False,
                "options":{"temperature":0,"num_predict":256},
                "messages":[{"role":"system","content":f"You are concise. benchmark namespace: {ns}"},{"role":"user","content":Q}]}).json()
            blank=not r["message"]["content"].strip()
            res[(pre,blank)]+=1; rows.append({"ns":ns,"blank":blank,"eval_count":r.get("eval_count")})
json.dump(rows,open(__import__("sys").argv[1],"w"),indent=0)
for pre in ("off","real"): print(pre, "blank", res[(pre,True)], "of", res[(pre,True)]+res[(pre,False)])
same=sum(1 for i in range(0,len(rows),2) if rows[i]["blank"]==rows[i+1]["blank"])
print("same outcome for off-/real- with the same timestamp:", same, "of", len(rows)//2)
