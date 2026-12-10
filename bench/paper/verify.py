# ruff: noqa: ASYNC240 -- a one-shot CLI; file I/O happens once, outside the request loop
"""Verify-before-serving: does asking a small LLM "same question?" fix false hits?

Reads the per-pair output of a cache-safety run (`pairs.jsonl.gz`), takes the
held-out test pairs a similarity cache would consider (similarity >= --floor,
plus exact matches), and asks a local verifier model whether the two questions
ask for the same answer. A hit is then served only if similarity, the guards
and the verifier all agree.

    python -m bench.paper.verify \
        bench/results/paper/cache_safety/qqp/fastembed_BAAI_bge-small-en-v1.5 \
        --model qwen2.5:3b --out bench/results/paper/verify/qqp/qwen2.5_3b

Verdicts are appended to `verdicts.jsonl` as they arrive, so an interrupted run
resumes where it stopped. Scoring is over the whole test split: a paraphrase
the verifier rejects counts against recall.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from bench.paper import meta, stats

PROMPT = (
    "You decide whether a cached answer to question A can be served as the answer "
    "to question B.\n"
    "Reply YES only if A and B ask for the same information, so one correct answer "
    "fully answers both. Reply NO if they differ in any detail that changes the "
    "answer (entity, number, time, negation, direction, scope).\n\n"
    "A: {a}\nB: {b}\n\nReply with exactly one word: YES or NO."
)
THRESHOLDS = [round(0.80 + 0.01 * i, 2) for i in range(19)]


def parse_verdict(text: str) -> bool | None:
    m = re.search(r"\b(yes|no)\b", text.strip().lower())
    return None if m is None else m.group(1) == "yes"


def candidate(row: dict[str, Any], floor: float) -> bool:
    return row["split"] == "test" and (row["exact"] or row["similarity"] >= floor)


def score_arm(
    rows: list[dict[str, Any]],
    verdicts: dict[int, bool | None],
    threshold: float,
    *,
    guards: bool = True,
    verify: bool,
) -> dict[str, Any]:
    """Confusion counts over all test rows for one arm at one threshold.

    An unparseable verdict (None) is treated as NO: fail closed.
    """
    tp = fp = fn = tn = 0
    for r in rows:
        hit = r["exact"] or (r["similarity"] >= threshold and (r["guard"] is None or not guards))
        if hit and verify and not r["exact"]:
            hit = bool(verdicts.get(r["idx"]))
        if hit and r["label"]:
            tp += 1
        elif hit:
            fp += 1
        elif r["label"]:
            fn += 1
        else:
            tn += 1
    hits = tp + fp
    return {
        "threshold": threshold,
        "verify": verify,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "hit_rate": hits / len(rows) if rows else None,
        "precision": tp / hits if hits else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "false_hit_rate": fp / hits if hits else None,
        "false_hit_ci": list(stats.wilson_ci(fp, hits)) if hits else None,
    }


def summarize(
    rows: list[dict[str, Any]], verdicts: dict[int, bool | None], latencies: list[float]
) -> dict[str, Any]:
    curves = {
        arm: [score_arm(rows, verdicts, t, verify=arm == "verify") for t in THRESHOLDS]
        for arm in ("similarity", "verify")
    }
    judged = [v for v in verdicts.values()]
    # Verifier as a classifier on the pairs it saw, against the gold label.
    by_idx = {r["idx"]: r for r in rows}
    seen = [(by_idx[i]["label"], v) for i, v in verdicts.items() if i in by_idx]
    agree = sum(1 for gold, v in seen if bool(v) == gold)
    # McNemar at the deployed threshold: does adding the verifier change which
    # served hits are correct?
    t = 0.84
    b = c = 0  # b: verifier fixed (sim wrong, verify right); c: verifier broke
    for r in rows:
        if r["exact"] or r["similarity"] < t or r["guard"] is not None:
            continue
        sim_correct = r["label"]  # similarity arm serves it
        ver_correct = bool(verdicts.get(r["idx"])) == r["label"]
        if ver_correct and not sim_correct:
            b += 1
        elif sim_correct and not ver_correct:
            c += 1
    return {
        "n_test": len(rows),
        "n_verified": len(verdicts),
        "unparseable": sum(1 for v in judged if v is None),
        "verifier_accuracy": agree / len(seen) if seen else None,
        "verifier_accuracy_ci": list(stats.wilson_ci(agree, len(seen))) if seen else None,
        "latency_ms": {
            "p50": stats.percentile(latencies, 50) if latencies else None,
            "p95": stats.percentile(latencies, 95) if latencies else None,
            "n": len(latencies),
        },
        "at_0.84": {arm: next(x for x in curves[arm] if x["threshold"] == t) for arm in curves},
        "mcnemar_at_0.84": {"fixed": b, "broke": c, **stats.mcnemar(b, c)},
        "curves": curves,
    }


async def ask(client: httpx.AsyncClient, url: str, model: str, a: str, b: str) -> tuple[str, float]:
    t0 = time.perf_counter()
    r = await client.post(
        f"{url}/api/generate",
        json={
            "model": model,
            "prompt": PROMPT.format(a=a, b=b),
            "stream": False,
            "options": {"temperature": 0, "num_predict": 4, "seed": 0},
        },
        timeout=120,
    )
    r.raise_for_status()
    return r.json()["response"], (time.perf_counter() - t0) * 1000


async def run(args: argparse.Namespace) -> int:
    src = Path(args.pairs_dir)
    with gzip.open(src / "pairs.jsonl.gz", "rt") as fh:
        rows = [json.loads(line) for line in fh]
    rows = [r for r in rows if r["split"] == "test"]
    todo = [r for r in rows if candidate(r, args.floor) and not r["exact"]]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    vpath = out / "verdicts.jsonl"
    verdicts: dict[int, bool | None] = {}
    latencies: list[float] = []
    if vpath.exists():
        for line in vpath.read_text().splitlines():
            v = json.loads(line)
            verdicts[v["idx"]] = v["verdict"]
            latencies.append(v["ms"])
    todo = [r for r in todo if r["idx"] not in verdicts]
    meta.write(
        out,
        meta.collect(
            phase="verify",
            seed=0,
            ollama=[args.model],
            config={"pairs": str(src), "floor": args.floor, "concurrency": args.concurrency},
        ),
    )
    print(f"{len(verdicts)} done, {len(todo)} to verify with {args.model}")
    sem = asyncio.Semaphore(args.concurrency)
    async with httpx.AsyncClient() as client:
        with vpath.open("a") as fh:

            async def one(r: dict[str, Any]) -> None:
                async with sem:
                    text, ms = await ask(client, args.ollama, args.model, r["a"], r["b"])
                v = parse_verdict(text)
                verdicts[r["idx"]] = v
                latencies.append(ms)
                fh.write(json.dumps({"idx": r["idx"], "verdict": v, "raw": text, "ms": ms}) + "\n")
                if len(verdicts) % 250 == 0:
                    fh.flush()
                    print(f"  {len(verdicts)}")

            await asyncio.gather(*(one(r) for r in todo))
    s = summarize(rows, verdicts, latencies)
    s["model"] = args.model
    s["source"] = str(src)
    (out / "summary.json").write_text(json.dumps(s, indent=2) + "\n")
    a = s["at_0.84"]
    print(
        json.dumps({k: {x: a[k][x] for x in ("precision", "recall", "false_hit_rate")} for k in a})
    )
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("pairs_dir")
    p.add_argument("--model", default="qwen2.5:3b")
    p.add_argument("--ollama", default="http://127.0.0.1:11434")
    p.add_argument("--floor", type=float, default=0.80)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--out", required=True)
    return asyncio.run(run(p.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
