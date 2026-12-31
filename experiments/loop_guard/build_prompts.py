"""Build the domain prompt set for the loop-guard checks from rows fetched via
the Hugging Face datasets-server (see SOURCES.md). Keeps the reference answer
where the set has one, for a later judge.
  python -I build_prompts.py <raw dir> <out.jsonl>"""
import glob, json, random, sys
from pathlib import Path
raw, out = Path(sys.argv[1]), Path(sys.argv[2])
rng = random.Random(20261231)
def rows(*names):
    r = []
    for n in names:
        for f in sorted(raw.glob(n)):
            r += [x["row"] for x in json.load(open(f))["rows"]]
    return r
def mc(q, choices):
    return q.strip() + "\n" + "\n".join(f"{'ABCD'[i]}. {c}" for i, c in enumerate(choices)) + "\nAnswer with the letter and explain briefly."
def pick(xs, n):
    xs = list(xs); rng.shuffle(xs); return xs[:n]
P = []
def add(domain, source, prompt, ref=None):
    P.append({"id": f"{domain}-{len([p for p in P if p['domain'] == domain]):03d}", "domain": domain, "source": source, "prompt": prompt, "reference": ref})
for r in pick(rows("pubmedqa.json"), 50): add("medicine", "PubMedQA", r["question"], r["final_decision"])
for r in pick(rows("medmcqa.json"), 50): add("medicine", "MedMCQA", mc(r["question"], [r["opa"], r["opb"], r["opc"], r["opd"]]), "ABCD"[r["cop"]] if isinstance(r.get("cop"), int) else None)
for r in pick(rows("mmlu_clinical.json") + rows("mmlu_collmed.json"), 50): add("medicine", "MMLU " + r["subject"], mc(r["question"], r["choices"]), "ABCD"[r["answer"]])
for r in pick(rows("mmlu_law*.json"), 60): add("law", "MMLU professional_law", mc(r["question"], r["choices"]), "ABCD"[r["answer"]])
for r in pick(rows("mmlu_intlaw.json") + rows("mmlu_juris.json"), 50): add("law", "MMLU " + r["subject"], mc(r["question"], r["choices"]), "ABCD"[r["answer"]])
for r in pick(rows("legal_ruleqa.json"), 40): add("law", "LegalBench rule_qa", r["text"], r["answer"])
for r in pick(rows("finalp*.json"), 100): add("finance", "finance-alpaca", (r["instruction"] + ("\n" + r["input"] if r["input"] else "")).strip(), r["output"])
for r in pick(rows("mmlu_acct.json"), 50): add("finance", "MMLU professional_accounting", mc(r["question"], r["choices"]), "ABCD"[r["answer"]])
by_intent = {}
for r in pick(rows("bitext_*.json"), 100000):
    by_intent.setdefault(r["intent"], []).append(r)
k = 0
while len([p for p in P if p["domain"] == "support"]) < 150 and any(by_intent.values()):
    for intent in sorted(by_intent):  # round robin over intents
        if by_intent[intent] and len([p for p in P if p["domain"] == "support"]) < 150:
            r = by_intent[intent].pop()
            add("support", "Bitext " + intent, r["instruction"], r["response"])
for r in pick(rows("humaneval*.json"), 100): add("code", "HumanEval " + r["task_id"], "Complete this Python function:\n\n" + r["prompt"], r["canonical_solution"])
for r in pick(rows("mbpp.json"), 50): add("code", "MBPP", r["prompt"] + "\nWrite it in Python.", r["code"])
for line in open(Path(__file__).with_name("repeat_prompts.txt")):
    if line.strip(): add("asked_repetition", "own", line.strip())
out.write_text("".join(json.dumps(p) + "\n" for p in P))
from collections import Counter
print(len(P), Counter(p["domain"] for p in P))
