"""Cache correctness evaluation.

Answers the questions the latency benchmark cannot:

  * paraphrase-only precision (canonicals excluded, they are trivially correct)
  * the same with and without the numeric / negation / antonym guards
  * AUROC of the embedding score against the best wrong neighbour
  * the same on a fresh holdout corpus that was never used to tune anything

    python bench/evaluate_cache.py                 # main corpus
    python bench/evaluate_cache.py --holdout       # fresh hard negatives
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from bench import corpus as main_corpus  # noqa: E402
from bench import holdout as holdout_corpus  # noqa: E402
from gateway.cache.embedding import FastEmbedProvider  # noqa: E402
from gateway.cache.text import guard_reason, normalize  # noqa: E402

THRESHOLDS = [round(x / 100, 2) for x in range(70, 96, 1)]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson interval. A bare percentage on 45 samples is misleading."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def fmt_ci(k: int, n: int) -> str:
    if n == 0:
        return "—"
    lo, hi = wilson(k, n)
    return f"{k}/{n} = {k / n * 100:.1f}% (95% CI {lo * 100:.1f}–{hi * 100:.1f}%)"


def auroc(pos: np.ndarray, neg: np.ndarray) -> float:
    if not len(pos) or not len(neg):
        return float("nan")
    all_s = np.concatenate([pos, neg])
    ranks = np.argsort(np.argsort(all_s)).astype(np.float64) + 1.0
    r_pos = ranks[: len(pos)]
    return float((r_pos.sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


async def embed_all(texts: list[str], provider) -> np.ndarray:
    out = []
    for i in range(0, len(texts), 64):
        out.extend(await provider.embed_batch(texts[i : i + 64]))
    return np.vstack(out).astype(np.float32)


def evaluate(
    records: list[dict],
    S: np.ndarray,
    canon_idx: list[int],
    threshold: float,
    use_guards: bool,
    normalized: list[str],
) -> dict:
    """Top-1 over the canonical index, optionally with guards."""
    correct = wrong = missed = guarded = 0
    para_correct = para_wrong = para_total = 0
    for i, rec in enumerate(records):
        if rec["kind"] != "paraphrase":
            continue
        para_total += 1
        best_k, best_s = -1, -1.0
        for k, _ci in enumerate(canon_idx):
            if S[i, k] > best_s:
                best_s = float(S[i, k])
                best_k = k
        if best_s < threshold:
            missed += 1
            continue
        cand = canon_idx[best_k]
        if use_guards and guard_reason(normalized[i], normalized[cand]):
            guarded += 1
            missed += 1
            continue
        if records[cand]["group"] == rec["group"]:
            correct += 1
            para_correct += 1
        else:
            wrong += 1
            para_wrong += 1
    hits = correct + wrong
    return {
        "threshold": threshold,
        "guards": use_guards,
        "paraphrases": para_total,
        "correct": correct,
        "wrong": wrong,
        "missed": missed,
        "guarded": guarded,
        "precision": round(correct / hits, 4) if hits else None,
        "recall": round(correct / para_total, 4) if para_total else None,
    }


async def run(name: str, groups, iter_requests, provider, out_lines: list[str]) -> dict:
    records = iter_requests()
    normalized = [normalize("user: " + r["prompt"]) for r in records]
    V = await embed_all(normalized, provider)
    canon_idx = [i for i, r in enumerate(records) if r["kind"] == "canonical"]
    C = V[canon_idx]
    S = np.clip(V @ C.T, -1, 1)

    pos, neg = [], []
    for i, rec in enumerate(records):
        if rec["kind"] != "paraphrase":
            continue
        best = -1.0
        own = None
        for k, ci in enumerate(canon_idx):
            if records[ci]["group"] == rec["group"]:
                own = float(S[i, k])
            else:
                best = max(best, float(S[i, k]))
        if own is not None:
            pos.append(own)
        neg.append(best)
    pos_a, neg_a = np.array(pos), np.array(neg)
    score = auroc(pos_a, neg_a)

    rows_plain = [evaluate(records, S, canon_idx, t, False, normalized) for t in THRESHOLDS]
    rows_guard = [evaluate(records, S, canon_idx, t, True, normalized) for t in THRESHOLDS]

    out_lines += [
        f"## {name}",
        "",
        f"{len(records)} prompts, {len(canon_idx)} canonicals, "
        f"{len(pos)} paraphrases. AUROC (own vs best wrong): **{score:.4f}**.",
        "",
        "Paraphrase-only precision and recall (canonicals excluded, so a "
        "trivially correct self-match cannot inflate precision):",
        "",
        "| threshold | precision (no guards) | recall (no guards) | precision (guards) | recall (guards) | guarded out |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for a, b in zip(rows_plain, rows_guard):
        out_lines.append(
            f"| {a['threshold']:.2f} | {fmt(a['precision'])} | {fmt(a['recall'])} | "
            f"{fmt(b['precision'])} | {fmt(b['recall'])} | {b['guarded']} |"
        )
    out_lines.append("")

    shipped = 0.84
    a = next(r for r in rows_plain if abs(r["threshold"] - shipped) < 1e-9)
    b = next(r for r in rows_guard if abs(r["threshold"] - shipped) < 1e-9)
    out_lines += [
        f"At the shipped threshold **{shipped:.2f}**:",
        "",
        f"- without guards: precision {fmt_ci(a['correct'], a['correct'] + a['wrong'])}, "
        f"recall {fmt_ci(a['correct'], a['paraphrases'])}",
        f"- with guards: precision {fmt_ci(b['correct'], b['correct'] + b['wrong'])}, "
        f"recall {fmt_ci(b['correct'], b['paraphrases'])} "
        f"({b['guarded']} rejected by a guard)",
        "",
    ]
    return {
        "name": name,
        "auroc": score,
        "at_0.84": {"plain": a, "guards": b},
        "rows_plain": rows_plain,
        "rows_guards": rows_guard,
    }


def fmt(v) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--model", default="BAAI/bge-small-en-v1.5")
    p.add_argument("--holdout", action="store_true", help="evaluate only the holdout corpus")
    p.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "calibration.md")
    p.add_argument("--json", type=Path, default=ROOT / "bench" / "results" / "calibration.json")
    args = p.parse_args()

    provider = FastEmbedProvider(args.model)
    lines = [
        "# Semantic cache calibration",
        "",
        f"Model: `{provider.id}`",
        "",
        "Precision here is **paraphrase-only**: canonical self-matches are excluded, "
        "because including them inflates precision by construction.",
        "",
    ]
    payload: dict = {"model": provider.id}

    if args.holdout:
        payload["holdout"] = await run(
            "Holdout hard negatives (never used to tune guards)",
            holdout_corpus.GROUPS,
            holdout_corpus.iter_requests,
            provider,
            lines,
        )
    else:
        payload["main"] = await run(
            "Tuning corpus (40 groups, guards were designed against these collisions)",
            main_corpus.GROUPS,
            main_corpus.iter_requests,
            provider,
            lines,
        )
        payload["holdout"] = await run(
            "Holdout hard negatives (never used to tune guards)",
            holdout_corpus.GROUPS,
            holdout_corpus.iter_requests,
            provider,
            lines,
        )

        def combined_requests():
            return main_corpus.iter_requests() + holdout_corpus.iter_requests()

        payload["combined"] = await run(
            "Combined index (55 canonicals): holdout paraphrases face all distractors",
            None,
            combined_requests,
            provider,
            lines,
        )

    lines += [
        "## How to read this",
        "",
        "- The tuning corpus row is optimistic: the guards were chosen after "
        "looking at its collisions. Treat it as an upper bound.",
        "- The holdout row is the honest generalisation check. If precision "
        "drops there, the guards do not generalise and the README should say so.",
        "- A 40-group corpus is small. Neither row is a production guarantee; "
        "per-tenant calibration plus sampled human review is the real answer.",
        "",
        f"Reproduce: `python bench/evaluate_cache.py`",
        "",
    ]
    args.out.write_text("\n".join(lines) + "\n")
    args.json.write_text(json.dumps(payload, indent=2) + "\n")
    for key in ("main", "holdout", "combined"):
        if key in payload:
            d = payload[key]
            print(
                f"{key}: AUROC {d['auroc']:.4f} | at 0.84 plain "
                f"{d['at_0.84']['plain']['precision']} / guards "
                f"{d['at_0.84']['guards']['precision']}"
            )
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    import asyncio

    raise SystemExit(asyncio.run(main()))
