import json, sys, httpx
sys.path.insert(0, "src")  # run from the repo root
from gateway.loops import find_loop
P = "Why is rejecting work early better than letting a queue grow?"
NSS = ["off-alone-0", "off-alone-1", "off-alone-2", "off-c-0", "off-c-2", "off-c-3"]
SETTINGS = [("baseline", {}), ("repeat_penalty 1.3", {"repeat_penalty": 1.3}),
            ("frequency_penalty 1.0", {"frequency_penalty": 1.0}),
            ("temperature 0.7, seed 1", {"temperature": 0.7, "seed": 1})]
out = open(sys.argv[1], "w")
with httpx.Client(timeout=300) as c:
    for np_ in (256, 1024):
        for name, extra in SETTINGS:
            for ns in NSS:
                body = {"model": "qwen2.5:0.5b", "stream": True,
                        "options": {"temperature": 0, "num_predict": np_, **extra},
                        "messages": [{"role": "system", "content": f"You are concise. benchmark namespace: {ns}"},
                                     {"role": "user", "content": P}]}
                text, err, dr = "", None, None
                with c.stream("POST", "http://127.0.0.1:11435/api/chat", json=body) as r:
                    for line in r.iter_lines():
                        if not line.strip(): continue
                        o = json.loads(line)
                        err = o.get("error", err); dr = o.get("done_reason", dr)
                        text += (o.get("message") or {}).get("content", "")
                lp = find_loop(text)
                rec = {"num_predict": np_, "setting": name, "ns": ns, "done_reason": dr, "error": err,
                       "loop": bool(lp), "chars": len(text), "text": text}
                out.write(json.dumps(rec) + "\n"); out.flush()
                print(np_, name, ns, dr, err, "LOOP" if lp else "", len(text), repr(text[:70]), flush=True)
