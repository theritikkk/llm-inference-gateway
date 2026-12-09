"""Phases 2-3: cache safety on labeled paraphrase pairs, and the embedder sweep.

For each labeled pair (A, B) from PAWS (labeled_final) or QQP, sentence A is
stored through the real SemanticCache (MemoryStore, one namespace per pair) and
sentence B is looked up. The lookup runs with the threshold disabled, so every
pair yields its cosine similarity and the guard verdict; hits at any threshold
are then computed offline from those two numbers:

    guards on:  hit = exact or (similarity >= t and no guard fired)
    guards off: hit = exact or (similarity >= t)

The threshold is chosen on the dev split and reported on the held-out test
split. A "false hit" is a served hit whose gold label says the pair is not a
paraphrase: the cache would have returned another question's answer.

    python -m bench.paper.cache_safety --dataset paws --embedder fastembed:BAAI/bge-small-en-v1.5
    python -m bench.paper.cache_safety --dataset qqp --embedder ollama:nomic-embed-text

Raw per-pair rows go to pairs.jsonl; summary.json holds the curves, AUROC,
Wilson intervals, the chosen threshold and McNemar (guards on vs off).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from bench.paper import meta as run_meta
from bench.paper import stats

THRESHOLDS = [round(0.70 + 0.01 * i, 2) for i in range(29)]  # 0.70 .. 0.98
OUT_ROOT = Path("bench/results/paper/cache_safety")
SAFE_PRECISION = 0.99


@dataclass(slots=True)
class PairResult:
    split: str
    idx: int
    label: bool  # gold: True = paraphrase / duplicate
    similarity: float
    guard: str | None  # guard that would reject the hit, if any
    exact: bool  # normalized texts identical: served regardless of threshold
    a: str
    b: str


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------


def load_pairs(
    dataset: str, limit: int | None, seed: int
) -> dict[str, list[tuple[str, str, bool]]]:
    """Return {"dev": [...], "test": [...]} of (sentence_a, sentence_b, label)."""
    from datasets import load_dataset

    rng = random.Random(seed)
    if dataset == "paws":
        ds = load_dataset("google-research-datasets/paws", "labeled_final")
        splits = {
            "dev": [(r["sentence1"], r["sentence2"], bool(r["label"])) for r in ds["validation"]],
            "test": [(r["sentence1"], r["sentence2"], bool(r["label"])) for r in ds["test"]],
        }
    elif dataset == "qqp":
        # GLUE's QQP test split is unlabeled, so the labeled validation split is
        # divided into dev and test with a seeded shuffle.
        ds = load_dataset("nyu-mll/glue", "qqp")
        rows = [(r["question1"], r["question2"], bool(r["label"])) for r in ds["validation"]]
        rng.shuffle(rows)
        half = len(rows) // 2
        splits = {"dev": rows[:half], "test": rows[half:]}
    else:
        raise ValueError(f"unknown dataset {dataset!r}")
    if limit:
        splits = {k: rng.sample(v, min(limit, len(v))) for k, v in splits.items()}
    return splits


# --------------------------------------------------------------------------
# Scoring (pure; unit tested)
# --------------------------------------------------------------------------


def is_hit(r: PairResult, threshold: float, guards: bool) -> bool:
    if r.exact:
        return True
    if r.similarity < threshold:
        return False
    return r.guard is None or not guards


def score(rows: list[PairResult], threshold: float, guards: bool) -> dict[str, Any]:
    tp = fp = fn = tn = 0
    for r in rows:
        hit = is_hit(r, threshold, guards)
        if hit and r.label:
            tp += 1
        elif hit:
            fp += 1
        elif r.label:
            fn += 1
        else:
            tn += 1
    hits, positives, negatives = tp + fp, tp + fn, fp + tn
    precision = tp / hits if hits else None
    recall = tp / positives if positives else None
    f05 = None
    if precision and recall:
        f05 = 1.25 * precision * recall / (0.25 * precision + recall)
    return {
        "threshold": threshold,
        "guards": guards,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "hit_rate": hits / len(rows) if rows else None,
        "precision": precision,
        "recall": recall,
        "f05": f05,
        # Share of served hits that are wrong: what a user of the cache sees.
        "false_hit_rate": fp / hits if hits else None,
        "false_hit_ci": list(stats.wilson_ci(fp, hits)) if hits else None,
        # Share of non-paraphrase lookups that were served anyway.
        "false_positive_rate": fp / negatives if negatives else None,
        "false_positive_ci": list(stats.wilson_ci(fp, negatives)) if negatives else None,
    }


def curve(rows: list[PairResult], guards: bool) -> list[dict[str, Any]]:
    return [score(rows, t, guards) for t in THRESHOLDS]


def choose_threshold(dev_curve: list[dict[str, Any]]) -> dict[str, Any]:
    """Pick thresholds on dev only.

    best_f05: maximizes F0.5 (precision weighted twice as much as recall).
    safe:     lowest threshold whose dev precision is >= SAFE_PRECISION, or None.
    """
    scored = [c for c in dev_curve if c["f05"] is not None]
    best = max(scored, key=lambda c: (c["f05"], c["threshold"]))["threshold"] if scored else None
    safe = next(
        (c["threshold"] for c in dev_curve if (c["precision"] or 0) >= SAFE_PRECISION),
        None,
    )
    return {"best_f05": best, "safe": safe}


def guard_ablation(rows: list[PairResult], threshold: float) -> dict[str, Any]:
    """McNemar on per-pair correctness, guards on vs off, at one threshold."""
    on_right_off_wrong = off_right_on_wrong = 0
    for r in rows:
        on_ok = is_hit(r, threshold, True) == r.label
        off_ok = is_hit(r, threshold, False) == r.label
        if on_ok and not off_ok:
            on_right_off_wrong += 1
        elif off_ok and not on_ok:
            off_right_on_wrong += 1
    return {
        "threshold": threshold,
        "guards_fixed": on_right_off_wrong,
        "guards_broke": off_right_on_wrong,
        "mcnemar": stats.mcnemar(on_right_off_wrong, off_right_on_wrong),
    }


def summarize(rows: list[PairResult]) -> dict[str, Any]:
    by_split = {s: [r for r in rows if r.split == s] for s in ("dev", "test")}
    out: dict[str, Any] = {"n": {k: len(v) for k, v in by_split.items()}}
    for split, rs in by_split.items():
        labels = [r.label for r in rs]
        out[split] = {
            "positives": sum(labels),
            "exact": sum(r.exact for r in rs),
            "guard_fired": {
                g: sum(1 for r in rs if r.guard == g)
                for g in sorted({r.guard for r in rs if r.guard})
            },
            "curve_guards_on": curve(rs, True),
            "curve_guards_off": curve(rs, False),
        }
        if 0 < sum(labels) < len(labels):
            out[split]["auroc_guards_off"] = stats.auroc([r.similarity for r in rs], labels)
            out[split]["auroc_guards_on"] = stats.auroc(
                [r.similarity if r.guard is None else -1.0 for r in rs], labels
            )
    chosen = {
        "guards_on": choose_threshold(out["dev"]["curve_guards_on"]),
        "guards_off": choose_threshold(out["dev"]["curve_guards_off"]),
    }
    out["chosen"] = chosen
    test = by_split["test"]
    out["test_at_chosen"] = {}
    for arm, picks in chosen.items():
        for kind, t in picks.items():
            if t is not None:
                out["test_at_chosen"][f"{arm}:{kind}"] = score(test, t, arm == "guards_on")
    t_ref = chosen["guards_on"]["best_f05"]
    if t_ref is not None:
        out["guard_ablation_test"] = guard_ablation(test, t_ref)
    out["test_at_0.84"] = {
        "guards_on": score(test, 0.84, True),
        "guards_off": score(test, 0.84, False),
    }
    return out


# --------------------------------------------------------------------------
# Running pairs through the real cache
# --------------------------------------------------------------------------


async def build_provider(spec: str):
    from gateway.cache.embedding import FastEmbedProvider, OllamaEmbedProvider

    kind, _, name = spec.partition(":")
    if kind == "fastembed":
        return await asyncio.to_thread(FastEmbedProvider, name)
    if kind == "ollama":
        p = OllamaEmbedProvider("http://127.0.0.1:11434", name)
        await p._probe()
        return p
    raise ValueError(f"embedder must be fastembed:<model> or ollama:<model>, got {spec!r}")


async def run_pairs(
    provider, splits: dict[str, list[tuple[str, str, bool]]], concurrency: int = 64
) -> list[PairResult]:
    from gateway.cache import EmbeddingBatcher, MemoryStore, SemanticCache
    from gateway.cache.text import normalize
    from gateway.config import Settings
    from gateway.metrics import GatewayMetrics
    from gateway.stats import Stats

    # Threshold below any cosine: every candidate is examined and the guard
    # verdict is recorded. Hits at real thresholds are computed afterwards.
    settings = Settings(
        backends=[],
        tenants={},
        redis_url="",
        cache_threshold=-1.0,
        cache_ambiguity_margin=0.0,
        cache_min_chars=1,
        cache_max_entries=10**8,
    )
    batcher = EmbeddingBatcher(provider, window_ms=2.0, max_batch=64)
    cache = SemanticCache(
        settings, MemoryStore(10**8, 10**6), batcher, GatewayMetrics(True), Stats()
    )
    sem = asyncio.Semaphore(concurrency)

    async def one(split: str, idx: int, a: str, b: str, label: bool) -> PairResult:
        async with sem:
            ns = f"pair:{split}:{idx}"
            # The gateway embeds the conversation text, which prefixes the role.
            ta, tb = normalize(f"user: {a}"), normalize(f"user: {b}")
            stored = await cache.store(
                ns,
                ta,
                "cached answer",
                finish_reason="stop",
                prompt_tokens=1,
                completion_tokens=1,
                backend="paper",
                model="paper",
            )
            if not stored:
                raise RuntimeError(f"store failed for {ns}")
            res = await cache.lookup(ns, tb)
            exact = res.reason == "exact"
            guard = (
                res.reason if res.result == "miss" and res.reason not in (None, "empty") else None
            )
            sim = 1.0 if exact else float(res.similarity if res.similarity is not None else -1.0)
            return PairResult(split, idx, label, sim, guard, exact, a, b)

    try:
        tasks = [
            one(split, i, a, b, label)
            for split, rows in splits.items()
            for i, (a, b, label) in enumerate(rows)
        ]
        return list(await asyncio.gather(*tasks))
    finally:
        await batcher.close()


def slug(spec: str) -> str:
    return spec.replace("/", "_").replace(":", "_")


def write_report(path: Path, dataset: str, embedder: str, s: dict[str, Any]) -> None:
    def pct(v):
        return "—" if v is None else f"{v * 100:.1f}%"

    def ci(v):
        return "—" if not v else f"[{v[0] * 100:.1f}, {v[1] * 100:.1f}]"

    lines = [
        f"# Cache safety: {dataset} / `{embedder}`",
        "",
        f"Pairs: dev {s['n']['dev']}, test {s['n']['test']}. "
        f"AUROC (test, guards off / on): {s['test'].get('auroc_guards_off', float('nan')):.3f} / "
        f"{s['test'].get('auroc_guards_on', float('nan')):.3f}.",
        f"Chosen on dev: guards on {s['chosen']['guards_on']}, guards off {s['chosen']['guards_off']}.",
        "",
        "| test, arm @ threshold | hit rate | precision | recall | false-hit rate [95% CI] | FPR [95% CI] |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    rows = dict(s["test_at_chosen"])
    rows.update({f"{k}:0.84": v for k, v in s["test_at_0.84"].items()})
    for name, r in rows.items():
        lines.append(
            f"| {name} @ {r['threshold']} | {pct(r['hit_rate'])} | {pct(r['precision'])} | "
            f"{pct(r['recall'])} | {pct(r['false_hit_rate'])} {ci(r['false_hit_ci'])} | "
            f"{pct(r['false_positive_rate'])} {ci(r['false_positive_ci'])} |"
        )
    if "guard_ablation_test" in s:
        g = s["guard_ablation_test"]
        lines += [
            "",
            f"Guard ablation at {g['threshold']} (test): guards corrected {g['guards_fixed']} "
            f"pairs and broke {g['guards_broke']}; McNemar p = {g['mcnemar']['p_value']:.3g}.",
        ]
    path.write_text("\n".join(lines) + "\n")


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dataset", choices=["paws", "qqp"], required=True)
    ap.add_argument("--embedder", required=True, help="fastembed:<model> or ollama:<model>")
    ap.add_argument("--limit", type=int, default=4000, help="pairs per split (0 = all)")
    ap.add_argument("--seed", type=int, default=stats.DEFAULT_SEED)
    ap.add_argument("--out", type=Path, default=OUT_ROOT)
    args = ap.parse_args()

    out = args.out / args.dataset / slug(args.embedder)
    out.mkdir(parents=True, exist_ok=True)
    splits = load_pairs(args.dataset, args.limit or None, args.seed)
    provider = await build_provider(args.embedder)
    started = time.perf_counter()
    rows = await run_pairs(provider, splits)
    wall = time.perf_counter() - started

    with (out / "pairs.jsonl").open("w") as fh:
        for r in rows:
            fh.write(json.dumps(asdict(r)) + "\n")
    summary = summarize(rows)
    summary["wall_s"] = round(wall, 2)
    summary["embedder_id"] = provider.id
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    write_report(out / "report.md", args.dataset, args.embedder, summary)
    run_meta.write(
        out,
        run_meta.collect(
            phase="cache_safety",
            seed=args.seed,
            config={
                "dataset": args.dataset,
                "embedder": args.embedder,
                "embedder_id": provider.id,
                "limit_per_split": args.limit,
                "thresholds": THRESHOLDS,
                "text_form": "normalize('user: ' + sentence)",
            },
            ollama=[args.embedder.split(":", 1)[1]] if args.embedder.startswith("ollama:") else [],
        ),
    )
    print((out / "report.md").read_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
