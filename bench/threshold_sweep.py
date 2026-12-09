"""Measure paraphrase recall vs cross-topic false positives per threshold.

The cache is simulated against the 40 canonical entries only. For every
query we rank the canonicals by cosine, walk the top three, and serve the
first one that clears the threshold and the guards -- exactly what
`SemanticCache.lookup_vector` does. That makes the false-positive column a
realistic count of wrong answers the gateway would have served, not just a
pairwise similarity tally.

Outputs:
    bench/results/sweep.json
    bench/results/sweep.md
    bench/results/similarity_pairs.json
"""

from __future__ import annotations

import json
import os
import statistics
from pathlib import Path

import numpy as np

from bench.corpus import GROUPS, iter_requests
from gateway.cache.embedding import FastEmbedProvider
from gateway.cache.text import guard_reason, normalize

ROOT = Path(__file__).resolve().parent.parent
# SWEEP_OUT lets a regression run write elsewhere without touching committed results.
OUT = Path(os.environ.get("SWEEP_OUT", ROOT / "bench" / "results"))
THRESHOLDS = [round(0.80 + i * 0.01, 2) for i in range(19)]  # 0.80 .. 0.98


def cache_text(prompt: str) -> str:
    # The gateway stores and queries `conversation_text(messages)`, which
    # prefixes every user turn. Keep the sweep identical to the hot path.
    return normalize("user: " + prompt)


async def embed_all(texts: list[str], model: str) -> np.ndarray:
    provider = FastEmbedProvider(model)
    vectors: list[np.ndarray] = []
    batch = 64
    for start in range(0, len(texts), batch):
        vectors.extend(await provider.embed_batch(texts[start : start + batch]))
    return np.vstack(vectors).astype(np.float32)


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(p / 100 * (len(ordered) - 1)))))
    return ordered[index]


def simulate(
    query_index: int,
    sims: np.ndarray,
    query_texts: list[str],
    entry_texts: list[str],
    entry_groups: list[str],
    threshold: float,
    top_k: int = 3,
) -> dict:
    order = np.argsort(sims[query_index])[::-1][:top_k]
    for rank, idx in enumerate(order):
        similarity = float(sims[query_index, idx])
        if similarity < threshold:
            return {
                "decision": "miss",
                "reason": "below_threshold",
                "similarity": similarity,
                "matched_group": None,
                "guard": None,
                "rank": rank,
            }
        guard = guard_reason(query_texts[query_index], entry_texts[int(idx)])
        if guard:
            continue
        return {
            "decision": "hit",
            "reason": None,
            "similarity": similarity,
            "matched_group": entry_groups[int(idx)],
            "guard": None,
            "rank": rank,
        }
    best = order[0]
    return {
        "decision": "miss",
        "reason": "guarded",
        "similarity": float(sims[query_index, best]),
        "matched_group": entry_groups[int(best)],
        "guard": guard_reason(query_texts[query_index], entry_texts[int(best)]),
        "rank": 0,
    }


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 (once, before any I/O)
    records = iter_requests()
    entry_records = [r for r in records if r["kind"] == "canonical"]
    query_texts = [cache_text(r["prompt"]) for r in records]
    entry_texts = [cache_text(r["prompt"]) for r in entry_records]
    entry_groups = [r["group"] for r in entry_records]

    model = "BAAI/bge-small-en-v1.5"
    print(f"embedding {len(records)} prompts with {model} ...", flush=True)
    vectors = await embed_all(query_texts, model)
    entry_vectors = vectors[[i for i, r in enumerate(records) if r["kind"] == "canonical"]]
    assert entry_vectors.shape == (len(entry_records), vectors.shape[1])
    sims = np.clip(vectors @ entry_vectors.T, -1.0, 1.0)

    group_of = [r["group"] for r in records]
    kind_of = [r["kind"] for r in records]
    hard_of = {group.id: group.hard_negative_of for group in GROUPS}

    # Per-group similarity diagnostics (to its own canonical and the nearest
    # other canonical), plus guard outcomes.
    index_by_id = {record["id"]: i for i, record in enumerate(records)}
    group_rows = []
    for group in GROUPS:
        own_idx = entry_groups.index(group.id)
        canon_idx = index_by_id[f"{group.id}-c"]
        para_idx = [
            i for i, r in enumerate(records) if r["group"] == group.id and r["kind"] == "paraphrase"
        ]
        own_sims = [float(sims[i, own_idx]) for i in para_idx]
        other_sims = [
            (float(sims[i, j]), entry_groups[j])
            for i in para_idx
            for j in range(len(entry_groups))
            if entry_groups[j] != group.id
        ]
        nearest_other_sim, nearest_other_group = max(other_sims, key=lambda x: x[0])
        guard_rejects = sum(
            1 for i in para_idx if guard_reason(query_texts[i], entry_texts[own_idx])
        )
        pair = hard_of.get(group.id)
        pairwise = None
        if pair:
            other_idx = entry_groups.index(pair)
            pair_sims = [float(sims[i, other_idx]) for i in para_idx]
            pairwise = {
                "other": pair,
                "max_similarity": round(max(pair_sims), 4),
                "min_similarity": round(min(pair_sims), 4),
                "passed_guard": sum(
                    1
                    for i in para_idx
                    if guard_reason(query_texts[i], entry_texts[other_idx]) is None
                ),
                "queries": len(para_idx),
            }
        group_rows.append(
            {
                "group": group.id,
                "topic": group.topic,
                "hard_negative_of": pair,
                "canonical_self_similarity": round(float(sims[canon_idx, own_idx]), 4),
                "paraphrase_similarity": {
                    "min": round(min(own_sims), 4),
                    "p50": round(statistics.median(own_sims), 4),
                    "max": round(max(own_sims), 4),
                },
                "own_guard_rejects": guard_rejects,
                "nearest_other": {
                    "group": nearest_other_group,
                    "max_similarity": round(nearest_other_sim, 4),
                },
                "hard_negative_pair": pairwise,
            }
        )

    # Threshold sweep over the realistic top-3 lookup simulation.
    sweep = []
    for threshold in THRESHOLDS:
        correct = wrong = misses = guarded = 0
        correct_para = 0
        total_para = 0
        wrong_examples = []
        for i, record in enumerate(records):
            result = simulate(i, sims, query_texts, entry_texts, entry_groups, threshold)
            if result["decision"] == "hit" and result["matched_group"] == record["group"]:
                correct += 1
                if record["kind"] == "paraphrase":
                    correct_para += 1
            elif result["decision"] == "hit":
                wrong += 1
                if len(wrong_examples) < 8:
                    wrong_examples.append(
                        {
                            "query": record["id"],
                            "query_group": record["group"],
                            "matched_group": result["matched_group"],
                            "similarity": round(result["similarity"], 4),
                            "query_prompt": record["prompt"],
                        }
                    )
            else:
                misses += 1
                if result["reason"] == "guarded":
                    guarded += 1
            if record["kind"] == "paraphrase":
                total_para += 1
        served = correct + wrong
        sweep.append(
            {
                "threshold": threshold,
                "correct_hits": correct,
                "wrong_hits": wrong,
                "misses": misses,
                "guard_blocked_misses": guarded,
                "hit_rate": round(correct / len(records), 4),
                "paraphrase_recall": round(correct_para / total_para, 4),
                "false_positive_rate": round(wrong / len(records), 4),
                "precision": round(correct / served, 4) if served else None,
                "upstream_calls_saved": correct,
                "wrong_examples": wrong_examples,
            }
        )

    safe = [row for row in sweep if row["wrong_hits"] == 0 and row["threshold"] >= 0.88]
    # Prefer the safe threshold with the best recall; break ties toward the
    # higher threshold (more conservative).
    recommended = max(safe, key=lambda r: (r["correct_hits"], r["threshold"])) if safe else sweep[0]
    at_recommended = recommended["threshold"]

    # Pairwise collision detail at the recommended threshold, for docs.
    pairs = []
    for i, record in enumerate(records):
        for j, entry in enumerate(entry_records):
            if entry["group"] == record["group"]:
                continue
            similarity = float(sims[i, j])
            if similarity < at_recommended:
                continue
            guard = guard_reason(query_texts[i], entry_texts[j])
            pairs.append(
                {
                    "query": record["id"],
                    "query_group": record["group"],
                    "entry_group": entry["group"],
                    "similarity": round(similarity, 4),
                    "guard": guard,
                    "would_serve": guard is None,
                }
            )
    pairs.sort(key=lambda p: p["similarity"], reverse=True)

    payload = {
        "corpus": {
            "groups": len(GROUPS),
            "prompts": len(records),
            "canonical_entries": len(entry_records),
            "embedder": f"fastembed:{model}:{vectors.shape[1]}:v1",
        },
        "recommended_threshold": at_recommended,
        "recommended": recommended,
        "thresholds": sweep,
        "groups": group_rows,
        "collision_pairs_at_recommended": pairs,
    }
    (OUT / "sweep.json").write_text(json.dumps(payload, indent=2) + "\n")
    (OUT / "similarity_pairs.json").write_text(
        json.dumps(
            [
                {
                    "query": r["id"],
                    "query_group": r["group"],
                    "entry_group": entry_groups[j],
                    "similarity": round(float(sims[i, j]), 4),
                    "guard": guard_reason(query_texts[i], entry_texts[j]),
                }
                for i, r in enumerate(records)
                for j in range(len(entry_groups))
                if entry_groups[j] != r["group"]
            ],
            indent=2,
        )
        + "\n"
    )

    lines = []
    lines.append("# Semantic cache threshold sweep\n")
    lines.append(
        "40 canonical prompts form the index; 120 paraphrases plus the 40 "
        "canonicals are replayed through a top-3 lookup that applies the numeric, "
        "negation, and antonym guards.\n"
    )
    lines.append(f"Embedder: `{payload['corpus']['embedder']}`\n")
    lines.append("## Threshold table\n")
    lines.append(
        "| threshold | correct hits | wrong hits | misses | guard-blocked | paraphrase recall | precision |"
    )
    lines.append("|---:|---:|---:|---:|---:|---:|---:|")
    for row in sweep:
        marker = " **recommended**" if row["threshold"] == at_recommended else ""
        lines.append(
            f"| {row['threshold']:.2f}{marker} | {row['correct_hits']} | {row['wrong_hits']} | "
            f"{row['misses']} | {row['guard_blocked_misses']} | {row['paraphrase_recall'] * 100:.1f}% | "
            f"{(row['precision'] or 0) * 100:.1f}% |"
        )
    lines.append("")
    lines.append("## Why the guards exist\n")
    hard = [g for g in group_rows if g["hard_negative_pair"]]
    if hard:
        lines.append(
            "| group | hard negative | max cross-sim | passed guard | own paraphrase p50 |"
        )
        lines.append("|---|---|---:|---:|---:|")
        for row in hard:
            pair = row["hard_negative_pair"]
            lines.append(
                f"| {row['group']} | {pair['other']} | {pair['max_similarity']:.4f} | "
                f"{pair['passed_guard']}/{pair['queries']} | {row['paraphrase_similarity']['p50']:.4f} |"
            )
        lines.append("")
    lines.append(
        f"At the recommended threshold of **{at_recommended:.2f}**, the simulated "
        f"cache serves {recommended['correct_hits']}/160 prompts correctly, "
        f"{recommended['wrong_hits']} incorrectly, and saves "
        f"{recommended['upstream_calls_saved']} upstream calls.\n"
    )
    (OUT / "sweep.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines[:40]))
    print(f"\nwrote {OUT / 'sweep.json'}")


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
