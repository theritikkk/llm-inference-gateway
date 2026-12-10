# ruff: noqa: ASYNC240 -- a CLI: file I/O happens between request batches
"""Phase 4: is a served cache hit actually a good answer to what was asked?

Each item is (question asked, answer the cache served, reference answer the
model gives when asked that question directly). Judges return one of
correct / partial / wrong.

Sources of items:
- `real`: semantic hits from the real-model runs (`real_model_requests.jsonl`);
  reference = the same prompt's cache_off answer from that run.
- `qqp`: held-out QQP pairs the deployed cache would serve at 0.84 (bge-small),
  stratified by gold label; answers generated locally (`generate`).
- `lmsys`: near-duplicate LMSYS-Chat-1M prompts per similarity band; answers
  generated locally. Never leaves the machine (dataset license).

    python -m bench.paper.judge items --real bench/results/real_model bench/results/paper/models
    python -m bench.paper.judge generate --model gemma3:4b
    python -m bench.paper.judge run --judge ollama:qwen2.5:7b
    python -m bench.paper.judge run --judge openai:gpt-4o-mini --budget-usd 4
    python -m bench.paper.judge run --judge openai:gpt-4o --sample 300 --budget-usd 4
    python -m bench.paper.judge label-page            # blind human labeling page
    python -m bench.paper.judge agree                 # kappa between all raters

Everything text-bearing lives in `.local/paper/judge/`; only verdict counts,
rates and agreement go to `bench/results/paper/judge/`.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import json
import os
import random
import re
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

from bench.paper import meta, stats

WORK = Path(".local/paper/judge")
OUT = Path("bench/results/paper/judge")
VERDICTS = ("correct", "partial", "wrong")
SEED = stats.DEFAULT_SEED

RUBRIC = """You are grading a cached answer served by an LLM gateway.
A user asked QUESTION. Instead of calling the model, the gateway replayed an
answer it had stored for a similar earlier question: SERVED. REFERENCE is what
the model answers when asked QUESTION directly (for comparison; it may itself
be imperfect or cut off).

Grade SERVED as an answer to QUESTION:
- correct: it answers what QUESTION asks; a user would be satisfied.
- partial: on topic and not misleading, but misses or answers only part of
  what QUESTION asks (different scope, detail, or emphasis).
- wrong: it answers a different question, contradicts what QUESTION needs, or
  would mislead the user.
Judge relevance and correctness for QUESTION, not style or length.

QUESTION:
{question}

SERVED:
{served}

REFERENCE:
{reference}

Reply with JSON only: {{"verdict": "correct" | "partial" | "wrong", "reason": "<one sentence>"}}"""

# USD per 1M tokens (input, output). Check the provider's pricing page; pass
# --price-in / --price-out to override.
PRICES = {"gpt-4o-mini": (0.15, 0.60), "gpt-4o": (2.50, 10.00), "gpt-4.1-mini": (0.40, 1.60)}


def item_id(*parts: str) -> str:
    return hashlib.sha1("\x1f".join(parts).encode()).hexdigest()[:12]


def parse_verdict(text: str) -> tuple[str | None, str]:
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
            v = str(obj.get("verdict", "")).strip().lower()
            if v in VERDICTS:
                return v, str(obj.get("reason", ""))
        except json.JSONDecodeError:
            pass
    words = re.findall(r"\b(correct|partial|wrong)\b", text.lower())
    return (words[0] if words else None), text.strip()[:200]


# --------------------------------------------------------------------------
# Items
# --------------------------------------------------------------------------


def real_items(paths: list[Path]) -> list[dict[str, Any]]:
    from bench.corpus import iter_requests

    prompts = {r["id"]: r["prompt"] for r in iter_requests()}
    items = []
    for f in sorted(p for root in paths for p in root.rglob("real_model_requests.jsonl")):
        run = str(f.parent)
        rows = [json.loads(line) for line in f.read_text().splitlines()]
        ref = {
            r["prompt_id"]: r
            for r in rows
            if r["phase"] == "cache_off" and r["status"] == 200 and r.get("content")
        }
        seen = set()
        for r in rows:
            if r["cache"] != "hit" or r["reason"] not in ("semantic", "alias"):
                continue
            pid = r["prompt_id"]
            if pid in seen or pid not in ref or not r.get("content"):
                continue
            seen.add(pid)
            items.append(
                {
                    "id": item_id(run, pid),
                    "source": "real",
                    "run": run,
                    "question": prompts[pid],
                    "served": r["content"],
                    "reference": ref[pid]["content"],
                    "reference_truncated": ref[pid].get("finish_reason") == "length",
                    "similarity": r.get("similarity"),
                    "wrong_group": bool(r.get("source_group"))
                    and r.get("source_group") != r["group"],
                }
            )
    return items


def pair_items(source: str, rows: list[dict[str, Any]], n: int, rng: random.Random) -> list[dict]:
    return [
        {
            "id": item_id(source, r["cached"], r["asked"]),
            "source": source,
            "cached_question": r["cached"],
            "question": r["asked"],
            "label": r.get("label"),
            "similarity": r.get("sim"),
            "band": r.get("band"),
        }
        for r in rng.sample(rows, min(n, len(rows)))
    ]


def qqp_rows(pairs_dir: Path) -> list[dict[str, Any]]:
    with gzip.open(pairs_dir / "pairs.jsonl.gz", "rt") as fh:
        rows = [json.loads(line) for line in fh]
    return [
        {"cached": r["a"], "asked": r["b"], "label": r["label"], "sim": r["similarity"]}
        for r in rows
        if r["split"] == "test"
        and r["similarity"] >= 0.84
        and r["guard"] is None
        and not r["exact"]
    ]


def build_items(args: argparse.Namespace) -> list[dict[str, Any]]:
    rng = random.Random(SEED)
    items = real_items([Path(p) for p in args.real])
    q = qqp_rows(Path(args.qqp))
    pos = [r for r in q if r["label"]]
    neg = [r for r in q if not r["label"]]
    items += pair_items("qqp", pos, args.qqp_n // 2, rng)
    items += pair_items("qqp", neg, args.qqp_n // 2, rng)
    lm = Path(args.lmsys)
    if lm.exists():
        rows = [json.loads(line) for line in lm.read_text().splitlines()]
        items += pair_items("lmsys", rows, args.lmsys_n, rng)
    return items


# --------------------------------------------------------------------------
# Answer generation for pair items (local, free)
# --------------------------------------------------------------------------


async def ollama_chat(
    client: httpx.AsyncClient, url: str, model: str, prompt: str, max_tokens: int, fmt=None
) -> str:
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {"temperature": 0, "num_predict": max_tokens, "seed": 0},
    }
    if fmt:
        body["format"] = fmt
    r = await client.post(f"{url}/api/chat", json=body, timeout=600)
    r.raise_for_status()
    return r.json()["message"]["content"]


async def generate(args: argparse.Namespace) -> int:
    items = load_items()
    todo = [it for it in items if it["source"] != "real" and "served" not in it]
    cache_path = WORK / f"answers_{args.model.replace(':', '_')}.jsonl"
    answers: dict[str, str] = {}
    if cache_path.exists():
        for line in cache_path.read_text().splitlines():
            a = json.loads(line)
            answers[a["q"]] = a["answer"]
    questions = sorted(
        {it[k] for it in todo for k in ("cached_question", "question")} - set(answers)
    )
    print(f"{len(questions)} questions to answer with {args.model}")
    sem = asyncio.Semaphore(args.concurrency)
    async with httpx.AsyncClient() as client:
        with cache_path.open("a") as fh:

            async def one(q: str) -> None:
                async with sem:
                    a = await ollama_chat(client, args.ollama, args.model, q, args.max_tokens)
                answers[q] = a
                fh.write(json.dumps({"q": q, "answer": a}) + "\n")
                fh.flush()

            await asyncio.gather(*(one(q) for q in questions))
    for it in items:
        if it["source"] != "real":
            it["served"] = answers.get(it["cached_question"])
            it["reference"] = answers.get(it["question"])
            it["answer_model"] = args.model
    save_items(items)
    return 0


# --------------------------------------------------------------------------
# Judges
# --------------------------------------------------------------------------


class Budget:
    def __init__(self, usd: float, price_in: float, price_out: float) -> None:
        self.usd, self.pin, self.pout = usd, price_in, price_out
        self.spent = 0.0
        self.tokens_in = self.tokens_out = 0

    def add(self, tin: int, tout: int) -> None:
        self.tokens_in += tin
        self.tokens_out += tout
        self.spent += tin / 1e6 * self.pin + tout / 1e6 * self.pout

    @property
    def exhausted(self) -> bool:
        return self.spent >= self.usd


async def judge_openai(client: httpx.AsyncClient, model: str, prompt: str, budget: Budget) -> str:
    key = os.environ["OPENAI_API_KEY"]
    for attempt in range(5):
        r = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"authorization": f"Bearer {key}"},
            json={
                "model": model,
                "temperature": 0,
                "max_tokens": 120,
                "seed": 0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=120,
        )
        if r.status_code in (429, 500, 502, 503) and attempt < 4:
            await asyncio.sleep(2**attempt)
            continue
        r.raise_for_status()
        body = r.json()
        u = body.get("usage", {})
        budget.add(u.get("prompt_tokens", 0), u.get("completion_tokens", 0))
        return body["choices"][0]["message"]["content"]
    raise RuntimeError("unreachable")


def judgeable(items: list[dict[str, Any]], include_lmsys: bool = True) -> list[dict[str, Any]]:
    return [
        it
        for it in items
        if it.get("served") and it.get("reference") and (include_lmsys or it["source"] != "lmsys")
    ]


async def run_judge(args: argparse.Namespace) -> int:
    kind, _, model = args.judge.partition(":")
    items = judgeable(load_items(), include_lmsys=kind != "openai" or args.allow_lmsys_api)
    rng = random.Random(SEED)
    if args.sample:
        items = rng.sample(items, min(args.sample, len(items)))
    out_path = WORK / f"verdicts_{kind}_{model.replace(':', '_')}.jsonl"
    done = set()
    if out_path.exists():
        done = {json.loads(line)["id"] for line in out_path.read_text().splitlines()}
    todo = [it for it in items if it["id"] not in done]
    pin, pout = PRICES.get(model, (args.price_in or 0.0, args.price_out or 0.0))
    budget = Budget(args.budget_usd, args.price_in or pin, args.price_out or pout)
    print(f"{len(done)} done, {len(todo)} to judge with {args.judge}")
    sem = asyncio.Semaphore(args.concurrency)
    async with httpx.AsyncClient() as client:
        with out_path.open("a") as fh:

            async def one(it: dict[str, Any]) -> None:
                if kind == "openai" and budget.exhausted:
                    return
                prompt = RUBRIC.format(
                    question=it["question"], served=it["served"], reference=it["reference"]
                )
                async with sem:
                    if kind == "openai":
                        if budget.exhausted:
                            return
                        text = await judge_openai(client, model, prompt, budget)
                    else:
                        text = await ollama_chat(
                            client, args.ollama, model, prompt, 120, fmt="json"
                        )
                v, reason = parse_verdict(text)
                fh.write(json.dumps({"id": it["id"], "verdict": v, "reason": reason}) + "\n")
                fh.flush()

            await asyncio.gather(*(one(it) for it in todo))
    if kind == "openai":
        print(
            f"spent ~${budget.spent:.3f} ({budget.tokens_in} in / {budget.tokens_out} out tokens)"
            + (" — budget reached, stopped" if budget.exhausted else "")
        )
    return 0


# --------------------------------------------------------------------------
# Human labels
# --------------------------------------------------------------------------


def label_sample(items: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """Stratified: half real-model hits, half QQP; never LMSYS (license)."""
    rng = random.Random(SEED + 1)
    pool = judgeable(items, include_lmsys=False)
    real = [it for it in pool if it["source"] == "real"]
    qqp = [it for it in pool if it["source"] == "qqp"]
    pick = rng.sample(real, min(n // 2, len(real)))
    pick += rng.sample(qqp, min(n - len(pick), len(qqp)))
    rng.shuffle(pick)
    return pick


def label_page(args: argparse.Namespace) -> int:
    items = label_sample(load_items(), args.n)
    data = [
        {"id": it["id"], "q": it["question"], "s": it["served"], "r": it["reference"]}
        for it in items
    ]
    # Script content is raw text (entities are not decoded): only "</" needs
    # escaping so the JSON cannot close the <script> element.
    page = LABEL_HTML.replace("__DATA__", json.dumps(data).replace("</", "<\\/"))
    dest = WORK / "label.html"
    dest.write_text(page)
    print(f"wrote {dest} with {len(data)} items")
    return 0


LABEL_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Cache answer labeling</title>
<style>
body{font:15px/1.5 system-ui,sans-serif;max-width:960px;margin:24px auto;padding:0 16px;color:#1a1a1a}
h1{font-size:18px} .box{border:1px solid #ddd;border-radius:8px;padding:12px 14px;margin:10px 0;
white-space:pre-wrap} .lab{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:#666}
button{font:inherit;padding:8px 16px;margin-right:8px;border-radius:6px;border:1px solid #888;
background:#fff;cursor:pointer} button.sel{background:#1a1a1a;color:#fff}
#bar{display:flex;gap:12px;align-items:center;margin:12px 0} .muted{color:#666}
</style></head><body>
<h1>Is the SERVED answer a good answer to the QUESTION?</h1>
<p class="muted">correct = answers what was asked · partial = on topic but misses part of it ·
wrong = answers a different question or misleads. Keys: 1 / 2 / 3, ← → to move.
Progress saves in this browser. Labeler name:
<input id="who" placeholder="your initials" size="8"></p>
<div id="bar"><span id="pos"></span><button onclick="go(-1)">← prev</button>
<button onclick="go(1)">next →</button><button onclick="exportJson()">Export labels</button>
<span id="done" class="muted"></span></div>
<div class="lab">Question</div><div class="box" id="q"></div>
<div class="lab">Served (from cache)</div><div class="box" id="s"></div>
<div class="lab">Reference (model asked directly)</div><div class="box" id="r"></div>
<div id="btns"><button data-v="correct">1 correct</button><button data-v="partial">2 partial</button>
<button data-v="wrong">3 wrong</button></div>
<script id="data" type="application/json">__DATA__</script>
<script>
const items = JSON.parse(document.getElementById('data').textContent);
const KEY = 'gw-labels-v1';
let labels = JSON.parse(localStorage.getItem(KEY) || '{}');
let i = Math.max(0, items.findIndex(x => !labels[x.id])); if (i < 0) i = 0;
const who = document.getElementById('who');
who.value = localStorage.getItem(KEY + '-who') || '';
who.oninput = () => localStorage.setItem(KEY + '-who', who.value);
function show() {
  const it = items[i];
  for (const k of ['q', 's', 'r']) document.getElementById(k).textContent = it[k];
  document.getElementById('pos').textContent = (i + 1) + ' / ' + items.length;
  document.getElementById('done').textContent =
    Object.keys(labels).length + ' labeled';
  document.querySelectorAll('#btns button').forEach(b =>
    b.classList.toggle('sel', labels[it.id] === b.dataset.v));
}
function set(v) { labels[items[i].id] = v; localStorage.setItem(KEY, JSON.stringify(labels));
  if (i < items.length - 1) i++; show(); }
function go(d) { i = Math.min(items.length - 1, Math.max(0, i + d)); show(); }
document.querySelectorAll('#btns button').forEach(b => b.onclick = () => set(b.dataset.v));
document.onkeydown = e => { if (e.target === who) return;
  if (e.key === '1') set('correct'); else if (e.key === '2') set('partial');
  else if (e.key === '3') set('wrong'); else if (e.key === 'ArrowLeft') go(-1);
  else if (e.key === 'ArrowRight') go(1); };
function exportJson() {
  const blob = new Blob([JSON.stringify({labeler: who.value, labels}, null, 1)],
    {type: 'application/json'});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
  a.download = 'labels_' + (who.value || 'anon') + '.json'; a.click();
}
show();
</script></body></html>
"""


# --------------------------------------------------------------------------
# Agreement and rates
# --------------------------------------------------------------------------


def load_raters() -> dict[str, dict[str, str]]:
    raters: dict[str, dict[str, str]] = {}
    for f in sorted(WORK.glob("verdicts_*.jsonl")):
        name = f.stem.removeprefix("verdicts_")
        raters[name] = {
            v["id"]: v["verdict"]
            for v in (json.loads(line) for line in f.read_text().splitlines())
            if v["verdict"]
        }
    for f in sorted(WORK.glob("labels_*.json")):
        d = json.loads(f.read_text())
        raters["human_" + (d.get("labeler") or f.stem.removeprefix("labels_"))] = d["labels"]
    return raters


def rates(verdicts: list[str]) -> dict[str, Any]:
    n = len(verdicts)
    c = Counter(verdicts)
    return {
        "n": n,
        **{
            v: {
                "rate": c[v] / n if n else None,
                "ci": list(stats.wilson_ci(c[v], n)) if n else None,
            }
            for v in VERDICTS
        },
    }


def agreement(a: dict[str, str], b: dict[str, str]) -> dict[str, Any]:
    common = sorted(set(a) & set(b))
    if len(common) < 2:
        return {"n": len(common), "kappa": None, "kappa_binary": None}
    x = [a[i] for i in common]
    y = [b[i] for i in common]
    bx = [v == "wrong" for v in x]
    by = [v == "wrong" for v in y]
    return {
        "n": len(common),
        "raw_agreement": sum(p == q for p, q in zip(x, y, strict=True)) / len(common),
        "kappa": stats.cohen_kappa(x, y),
        "kappa_binary": stats.cohen_kappa(bx, by),  # wrong vs not wrong
    }


def agree(args: argparse.Namespace) -> int:
    items = {it["id"]: it for it in load_items()}
    raters = load_raters()
    out: dict[str, Any] = {"raters": {}, "agreement": {}}
    for name, vs in raters.items():
        by_src: dict[str, Any] = {}
        for src in ("real", "qqp", "lmsys"):
            v = [vs[i] for i in vs if i in items and items[i]["source"] == src]
            if v:
                by_src[src] = rates(v)
        q = [i for i in vs if i in items and items[i]["source"] == "qqp"]
        by_label = {
            str(lab): rates([vs[i] for i in q if items[i]["label"] == lab]) for lab in (True, False)
        }
        wg = [i for i in vs if i in items and items[i]["source"] == "real"]
        by_wrong_group = {
            str(w): rates([vs[i] for i in wg if items[i]["wrong_group"] == w])
            for w in (True, False)
        }
        out["raters"][name] = {
            "by_source": by_src,
            "qqp_by_gold_label": by_label,
            "real_by_wrong_group": by_wrong_group,
        }
    names = sorted(raters)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            out["agreement"][f"{a}~{b}"] = agreement(raters[a], raters[b])
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(out, indent=2) + "\n")
    meta.write(OUT, meta.collect(phase="judge", seed=SEED, config={"raters": names}))
    print(json.dumps(out["agreement"], indent=1))
    return 0


# --------------------------------------------------------------------------


def load_items() -> list[dict[str, Any]]:
    return json.loads((WORK / "items.json").read_text())


def save_items(items: list[dict[str, Any]]) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "items.json").write_text(json.dumps(items, indent=1))


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("items")
    a.add_argument(
        "--real", nargs="+", default=["bench/results/real_model", "bench/results/paper/models"]
    )
    a.add_argument(
        "--qqp", default="bench/results/paper/cache_safety/qqp/fastembed_BAAI_bge-small-en-v1.5"
    )
    a.add_argument("--qqp-n", type=int, default=400)
    a.add_argument(
        "--lmsys", default=".local/paper/lmsys_near_pairs_fastembed_BAAI_bge-small-en-v1.5.jsonl"
    )
    a.add_argument("--lmsys-n", type=int, default=300)
    g = sub.add_parser("generate")
    g.add_argument("--model", default="gemma3:4b")
    g.add_argument("--ollama", default="http://127.0.0.1:11434")
    g.add_argument("--max-tokens", type=int, default=256)
    g.add_argument("--concurrency", type=int, default=4)
    r = sub.add_parser("run")
    r.add_argument("--judge", required=True, help="ollama:<model> or openai:<model>")
    r.add_argument("--ollama", default="http://127.0.0.1:11434")
    r.add_argument("--sample", type=int)
    r.add_argument("--concurrency", type=int, default=4)
    r.add_argument("--budget-usd", type=float, default=4.0)
    r.add_argument("--price-in", type=float)
    r.add_argument("--price-out", type=float)
    r.add_argument(
        "--allow-lmsys-api",
        action="store_true",
        help="send LMSYS-derived items to an API judge (off by default)",
    )
    lp = sub.add_parser("label-page")
    lp.add_argument("--n", type=int, default=200)
    sub.add_parser("agree")
    args = p.parse_args()
    if args.cmd == "items":
        items = build_items(args)
        save_items(items)
        print(Counter(it["source"] for it in items))
        return 0
    if args.cmd == "generate":
        return asyncio.run(generate(args))
    if args.cmd == "run":
        return asyncio.run(run_judge(args))
    if args.cmd == "label-page":
        return label_page(args)
    return agree(args)


if __name__ == "__main__":
    raise SystemExit(main())
