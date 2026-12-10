"""Real chat traffic (LMSYS-Chat-1M): how much semantic-cache opportunity is there?

The dataset is gated (accept its terms on Hugging Face and `hf auth login`).
Its license allows research use but not redistribution, so nothing derived
from the text is committed: prompts and near-duplicate examples stay in
`.local/paper/`; only aggregate counts go to `bench/results/paper/lmsys/`.

    python -m bench.paper.lmsys prep --n 20000          # first user turns, scrubbed
    python -m bench.paper.lmsys redundancy --embedder fastembed:BAAI/bge-small-en-v1.5

`redundancy` replays the prompts in dataset order through an empty cache and
asks, for each prompt, how similar the closest earlier prompt is: the hit rate
a semantic cache would see at each threshold, split into exact repeats and
paraphrase-only hits. It cannot say whether those hits would be correct (no
labels); `.local/paper/lmsys_near_pairs.jsonl` keeps a sample per similarity
band for the judge and the human labels.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import time
from pathlib import Path
from typing import Any

import numpy as np

from bench.paper import meta, stats

REPO = "lmsys/lmsys-chat-1m"
SHARD = "data/train-00000-of-00006-4feeb3f83346a0e9.parquet"
LOCAL = Path(".local/paper")
OUT = Path("bench/results/paper/lmsys")
THRESHOLDS = [0.80, 0.84, 0.88, 0.90, 0.92, 0.95, 0.98]
BANDS = [(0.80, 0.84), (0.84, 0.88), (0.88, 0.92), (0.92, 0.96), (0.96, 1.0001)]

_SCRUB = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"\b(?:sk|hf|ghp|xox[abp]|AKIA)[-_A-Za-z0-9]{12,}\b"), "<key>"),
    (re.compile(r"\+?\d[\d\s().-]{8,}\d"), "<phone>"),
]


def scrub(text: str) -> str:
    for rx, repl in _SCRUB:
        text = rx.sub(repl, text)
    return " ".join(text.split())


def first_user_turn(conversation: Any) -> str | None:
    for turn in conversation:
        if turn.get("role") == "user":
            return turn.get("content")
    return None


def keep(row: dict[str, Any], text: str | None) -> bool:
    if not text or not 10 <= len(text) <= 1000:
        return False
    if row.get("language") != "English":
        return False
    mod = row.get("openai_moderation")
    return not (mod is not None and len(mod) and any(m.get("flagged") for m in mod))


def prep(n: int) -> Path:
    import pyarrow.parquet as pq
    from huggingface_hub import hf_hub_download

    path = hf_hub_download(REPO, SHARD, repo_type="dataset")
    table = pq.read_table(path, columns=["conversation", "language", "openai_moderation"])
    out: list[str] = []
    for row in table.to_pylist():
        text = first_user_turn(row["conversation"])
        if keep(row, text):
            out.append(scrub(text))  # type: ignore[arg-type]
            if len(out) == n:
                break
    LOCAL.mkdir(parents=True, exist_ok=True)
    dest = LOCAL / "lmsys_prompts.json"
    dest.write_text(json.dumps(out))
    print(f"wrote {len(out)} prompts to {dest}")
    return dest


def nearest_earlier(vecs: np.ndarray, block: int = 2048) -> tuple[np.ndarray, np.ndarray]:
    """For each row i, the max cosine with any row j < i and that j (-1 for i=0).

    Rows must be L2-normalized.
    """
    n = len(vecs)
    best = np.full(n, -1.0, dtype=np.float32)
    arg = np.full(n, -1, dtype=np.int64)
    for start in range(0, n, block):
        q = vecs[start : start + block]
        sims = q @ vecs[: start + len(q)].T  # (b, start+b)
        for k in range(len(q)):
            i = start + k
            if i == 0:
                continue
            row = sims[k, :i]
            j = int(np.argmax(row))
            best[i], arg[i] = row[j], j
    return best, arg


def summarize(best: np.ndarray, exact: np.ndarray) -> dict[str, Any]:
    n = len(best)
    out: dict[str, Any] = {"n": n, "exact_repeat": int(exact.sum())}
    out["exact_repeat_rate"] = float(exact.mean()) if n else None
    out["at_threshold"] = {}
    for t in THRESHOLDS:
        hits = (best >= t) | exact
        para = hits & ~exact
        out["at_threshold"][f"{t:.2f}"] = {
            "hit_rate": float(hits.mean()),
            "hit_ci": list(stats.wilson_ci(int(hits.sum()), n)),
            "paraphrase_only_rate": float(para.mean()),
        }
    qs = [50, 75, 90, 95, 99]
    nonexact = best[~exact & (best > -1)]
    out["nearest_similarity_quantiles_non_exact"] = (
        {f"p{q}": float(np.percentile(nonexact, q)) for q in qs} if len(nonexact) else {}
    )
    return out


async def redundancy(embedder: str, limit: int | None, seed: int) -> dict[str, Any]:
    from bench.paper.cache_safety import build_provider, slug
    from gateway.cache.text import normalize

    prompts = json.loads((LOCAL / "lmsys_prompts.json").read_text())
    if limit:
        prompts = prompts[:limit]
    texts = [normalize(f"user: {p}") for p in prompts]
    provider = await build_provider(embedder)
    t0 = time.perf_counter()
    vecs: list[np.ndarray] = []
    for i in range(0, len(texts), 256):
        vecs.extend(await provider.embed_batch(texts[i : i + 256]))
    embed_s = time.perf_counter() - t0
    if hasattr(provider, "close"):
        await provider.close()
    mat = np.vstack(vecs).astype(np.float32)
    mat /= np.linalg.norm(mat, axis=1, keepdims=True)
    seen: set[str] = set()
    exact = np.zeros(len(texts), dtype=bool)
    for i, t in enumerate(texts):
        exact[i] = t in seen
        seen.add(t)
    best, arg = nearest_earlier(mat)
    s = summarize(best, exact)
    s.update({"embedder": embedder, "embed_s": embed_s, "source": f"{REPO}/{SHARD}"})
    # Sample of near pairs per band, kept locally for judging / labeling only.
    rng = random.Random(seed)
    with (LOCAL / f"lmsys_near_pairs_{slug(embedder)}.jsonl").open("w") as fh:
        for lo, hi in BANDS:
            idx = [i for i in range(len(best)) if lo <= best[i] < hi and not exact[i]]
            for i in rng.sample(idx, min(100, len(idx))):
                fh.write(
                    json.dumps(
                        {
                            "band": [lo, hi],
                            "sim": float(best[i]),
                            "cached": prompts[arg[i]],
                            "asked": prompts[i],
                        }
                    )
                    + "\n"
                )
    return s


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("prep")
    a.add_argument("--n", type=int, default=20000)
    b = sub.add_parser("redundancy")
    b.add_argument("--embedder", default="fastembed:BAAI/bge-small-en-v1.5")
    b.add_argument("--limit", type=int)
    b.add_argument("--seed", type=int, default=stats.DEFAULT_SEED)
    args = p.parse_args()
    if args.cmd == "prep":
        prep(args.n)
        return 0
    from bench.paper.cache_safety import slug

    s = asyncio.run(redundancy(args.embedder, args.limit, args.seed))
    out = OUT / slug(args.embedder)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(s, indent=2) + "\n")
    meta.write(
        out,
        meta.collect(
            phase="lmsys", seed=args.seed, config={"embedder": args.embedder, "n": s["n"]}
        ),
    )
    print(json.dumps({k: v for k, v in s.items() if k != "at_threshold"}, indent=1))
    print(json.dumps(s["at_threshold"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
