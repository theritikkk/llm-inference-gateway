"""GPTCache baseline on the same PAWS / QQP pairs as the cache-safety sweep.

Two steps, two environments (GPTCache pins old dependencies, so it lives in
its own venv, `.local/gptcache-venv`):

1. score (GPTCache venv): for every pair the sweep used, compute GPTCache's own
   hit score for "cache holds A, user asks B", for two published configs:
     - `gptcache_distance`: the default pipeline, Onnx paraphrase-albert
       embeddings + faiss L2 + SearchDistanceEvaluation (max_distance 4).
       Score = (4 - squared L2 of the normalized vectors) / 4 = 0.5 + 0.5 cos,
       the value GPTCache compares against `similarity_threshold * 4`
       (default threshold 0.8, i.e. cosine >= 0.6).
     - `gptcache_onnx_eval`: the same search, re-ranked by GPTCache's
       cross-encoder OnnxModelEvaluation (albert-duplicate-onnx), threshold 0.8.
   Writes `pairs.jsonl.gz` in the cache-safety format (no guards).
   The score is checked against GPTCache's real put/get path on a sample.

2. report (main venv): runs cache_safety.summarize on those rows, so the
   thresholds, metrics and intervals are computed exactly as for our cache,
   plus the result at GPTCache's default threshold 0.8.

    .local/gptcache-venv/bin/python -m bench.paper.gptcache_baseline score \
        --pairs bench/results/paper/cache_safety/qqp/fastembed_BAAI_bge-small-en-v1.5 \
        --out bench/results/paper/gptcache/qqp
    .venv/bin/python -m bench.paper.gptcache_baseline report bench/results/paper/gptcache/qqp
"""

from __future__ import annotations

import argparse
import gzip
import json
import time
from pathlib import Path
from typing import Any

ARMS = ("gptcache_distance", "gptcache_onnx_eval")
GPTCACHE_DEFAULT_THRESHOLD = 0.8


def distance_score(sq_l2: float, max_distance: float = 4.0) -> float:
    """SearchDistanceEvaluation, normalized to [0, 1] by its range."""
    d = min(max(sq_l2, 0.0), max_distance)
    return (max_distance - d) / max_distance


def _read_pairs(src: Path) -> list[dict[str, Any]]:
    with gzip.open(src / "pairs.jsonl.gz", "rt") as fh:
        return [json.loads(line) for line in fh]


def sample_per_split(rows: list[dict[str, Any]], n: int, seed: int) -> list[dict[str, Any]]:
    """A seeded random sample of up to n pairs from each split, in original order."""
    import random

    rng = random.Random(seed)
    keep: set[int] = set()
    for split in sorted({r["split"] for r in rows}):
        idx = [i for i, r in enumerate(rows) if r["split"] == split]
        keep.update(idx if len(idx) <= n else rng.sample(idx, n))
    return [r for i, r in enumerate(rows) if i in keep]


def score(args: argparse.Namespace) -> int:
    import numpy as np
    from gptcache.embedding import Onnx
    from gptcache.similarity_evaluation import OnnxModelEvaluation

    rows = _read_pairs(Path(args.pairs))
    if args.sample_per_split:
        rows = sample_per_split(rows, args.sample_per_split, args.seed)
    if args.limit:
        rows = rows[: args.limit]
    enc = Onnx()
    ev = OnnxModelEvaluation()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    scored: dict[str, list[dict[str, Any]]] = {arm: [] for arm in ARMS}
    for i, r in enumerate(rows):
        ea = np.asarray(enc.to_embeddings(r["a"]), dtype="float32")
        eb = np.asarray(enc.to_embeddings(r["b"]), dtype="float32")
        # GPTCache's data manager L2-normalizes vectors before they reach faiss
        # (IndexFlatL2 returns squared L2), so the distance is 2 - 2 cos.
        ea, eb = ea / np.linalg.norm(ea), eb / np.linalg.norm(eb)
        sq = float(np.sum((ea - eb) ** 2))
        base = {k: r[k] for k in ("split", "idx", "label", "a", "b")}
        exact = r["a"].strip().lower() == r["b"].strip().lower()
        scored["gptcache_distance"].append(
            {**base, "similarity": distance_score(sq), "guard": None, "exact": False}
        )
        s = ev.evaluation({"question": r["b"]}, {"question": r["a"]})
        scored["gptcache_onnx_eval"].append(
            {**base, "similarity": float(s), "guard": None, "exact": exact}
        )
        if (i + 1) % 500 == 0:
            print(f"  {i + 1}/{len(rows)}", flush=True)
    for arm, rs in scored.items():
        d = out / arm
        d.mkdir(exist_ok=True)
        with gzip.open(d / "pairs.jsonl.gz", "wt") as fh:
            for x in rs:
                fh.write(json.dumps(x) + "\n")
    check = end_to_end_check(rows[: args.check], scored["gptcache_distance"][: args.check])
    (out / "score_meta.json").write_text(
        json.dumps(
            {
                "source": args.pairs,
                "n": len(rows),
                "sample_per_split": args.sample_per_split,
                "seed": args.seed,
                "wall_s": time.perf_counter() - t0,
                "gptcache_version": __import__("gptcache").__version__,
                "end_to_end_check": check,
            },
            indent=2,
        )
        + "\n"
    )
    print(json.dumps(check))
    return 0 if check["mismatches"] == 0 else 1


def end_to_end_check(rows: list[dict[str, Any]], scored: list[dict[str, Any]]) -> dict[str, Any]:
    """Run real GPTCache put/get (default pipeline, threshold 0.8) per pair and
    confirm the hit decision matches the computed score."""
    import tempfile

    from gptcache import Cache, Config
    from gptcache.adapter.api import get, put
    from gptcache.embedding import Onnx
    from gptcache.manager import manager_factory
    from gptcache.processor.pre import get_prompt
    from gptcache.similarity_evaluation import SearchDistanceEvaluation

    enc = Onnx()
    mismatches = 0
    for r, s in zip(rows, scored, strict=True):
        with tempfile.TemporaryDirectory() as tmp:
            dm = manager_factory(
                "sqlite,faiss", data_dir=tmp, vector_params={"dimension": enc.dimension}
            )
            c = Cache()
            c.init(
                pre_embedding_func=get_prompt,
                embedding_func=enc.to_embeddings,
                data_manager=dm,
                similarity_evaluation=SearchDistanceEvaluation(),
                config=Config(similarity_threshold=GPTCACHE_DEFAULT_THRESHOLD),
            )
            put(r["a"], "ANSWER", cache_obj=c)
            hit = get(r["b"], cache_obj=c) is not None
            want = s["similarity"] >= GPTCACHE_DEFAULT_THRESHOLD
            mismatches += hit != want
    return {"pairs": len(rows), "mismatches": mismatches}


def report(args: argparse.Namespace) -> int:
    from bench.paper import cache_safety as cs

    root = Path(args.dir)
    for arm in ARMS:
        d = root / arm
        rows = [cs.PairResult(**x) for x in _read_pairs(d)]
        s = cs.summarize(rows)
        test = [r for r in rows if r.split == "test"]
        s["test_at_gptcache_default"] = cs.score(test, GPTCACHE_DEFAULT_THRESHOLD, False)
        s["embedder_id"] = arm
        (d / "summary.json").write_text(json.dumps(s, indent=2) + "\n")
        cs.write_report(d / "report.md", root.name, arm, s)
        x = s["test_at_gptcache_default"]
        with (d / "report.md").open("a") as fh:
            fh.write(
                f"\nAt GPTCache's default threshold 0.8 (test): hit rate {x['hit_rate']:.1%}, "
                f"precision {x['precision']:.1%}, recall {x['recall']:.1%}, "
                f"false-hit rate {x['false_hit_rate']:.1%} "
                f"[{x['false_hit_ci'][0]:.1%}, {x['false_hit_ci'][1]:.1%}].\n"
            )
        print((d / "report.md").read_text())
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("score")
    a.add_argument("--pairs", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--limit", type=int)
    a.add_argument("--sample-per-split", type=int)
    a.add_argument("--seed", type=int, default=20261210)
    a.add_argument("--check", type=int, default=100)
    b = sub.add_parser("report")
    b.add_argument("dir")
    args = p.parse_args()
    return score(args) if args.cmd == "score" else report(args)


if __name__ == "__main__":
    raise SystemExit(main())
