import json, sys
a, b = (json.load(open(f)) for f in sys.argv[1:3])
ra, rb = {r["i"]: r for r in a["rows"]}, {r["i"]: r for r in b["rows"]}
same = diff = 0
for i in ra:
    x, y = ra[i], rb[i]
    if x["error"] or y["error"]:
        print("ERR", i, x["kind"], x["error"], y["error"], repr(x["prompt"][:60])); continue
    if x["content"] == y["content"]: same += 1
    else: diff += 1; print("DIFF", i, x["kind"], repr(x["prompt"][:60]))
print(a["label"], a["wall_s"], "s |", b["label"], b["wall_s"], "s | identical", same, "different", diff)
