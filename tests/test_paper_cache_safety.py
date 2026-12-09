"""bench.paper.cache_safety: scoring, threshold choice, and the real-cache pass."""

from __future__ import annotations

import pytest

from bench.paper.cache_safety import (
    THRESHOLDS,
    PairResult,
    choose_threshold,
    curve,
    guard_ablation,
    is_hit,
    run_pairs,
    score,
    summarize,
)
from gateway.cache.embedding import HashingEmbedder


def pr(sim, label, guard=None, exact=False, split="test", idx=0):
    return PairResult(split, idx, label, sim, guard, exact, "a", "b")


def test_thresholds_cover_070_to_098():
    assert THRESHOLDS[0] == 0.70 and THRESHOLDS[-1] == 0.98 and len(THRESHOLDS) == 29


def test_is_hit_rules():
    assert is_hit(pr(0.5, True, exact=True), 0.9, True)  # exact always served
    assert not is_hit(pr(0.89, True), 0.9, True)
    assert is_hit(pr(0.95, True), 0.9, True)
    assert not is_hit(pr(0.95, False, guard="negation_mismatch"), 0.9, True)
    assert is_hit(pr(0.95, False, guard="negation_mismatch"), 0.9, False)


def test_score_counts_and_wilson():
    rows = [pr(0.95, True), pr(0.95, False), pr(0.5, True), pr(0.5, False)]
    s = score(rows, 0.9, True)
    assert (s["tp"], s["fp"], s["fn"], s["tn"]) == (1, 1, 1, 1)
    assert s["precision"] == 0.5 and s["recall"] == 0.5
    assert s["false_hit_rate"] == 0.5
    lo, hi = s["false_hit_ci"]
    assert lo < 0.5 < hi
    assert s["f05"] == pytest.approx(0.5)
    empty = score([pr(0.1, True)], 0.9, True)
    assert empty["precision"] is None and empty["false_hit_ci"] is None


def test_choose_threshold_uses_dev_curve():
    # Negatives sit at 0.85, positives at 0.95: anything above 0.85 is perfect.
    rows = [pr(0.95, True, idx=i) for i in range(10)] + [pr(0.85, False, idx=i) for i in range(10)]
    picks = choose_threshold(curve(rows, True))
    assert picks["safe"] == 0.86
    assert picks["best_f05"] >= 0.86
    assert choose_threshold(curve([pr(0.95, False)], True))["safe"] is None


def test_guard_ablation_counts_discordant_pairs():
    rows = [
        pr(0.95, False, guard="negation_mismatch"),  # guards fix this one
        pr(0.95, True, guard="numeric_mismatch"),  # guards break this one
        pr(0.95, True),
    ]
    g = guard_ablation(rows, 0.9)
    assert (g["guards_fixed"], g["guards_broke"]) == (1, 1)
    assert g["mcnemar"]["p_value"] == 1.0


async def test_run_pairs_through_the_real_cache():
    splits = {
        "dev": [
            ("How do I reverse a list?", "How do I reverse a list?", True),
            ("Why does Redis evict keys?", "Why doesn't Redis evict keys?", False),
        ],
        "test": [
            ("What is p95 latency?", "What is p99 latency?", False),
            ("enable caching in nginx", "disable caching in nginx", False),
        ],
    }
    rows = await run_pairs(HashingEmbedder(64), splits, concurrency=4)
    by = {(r.split, r.idx): r for r in rows}
    assert by[("dev", 0)].exact and by[("dev", 0)].similarity == 1.0
    assert by[("dev", 1)].guard == "negation_mismatch"
    assert by[("test", 0)].guard == "numeric_mismatch"
    assert by[("test", 1)].guard == "antonym_mismatch"
    assert all(-1.0 <= r.similarity <= 1.0 + 1e-6 for r in rows)
    s = summarize(rows)
    assert s["n"] == {"dev": 2, "test": 2}
    assert s["dev"]["guard_fired"] == {"negation_mismatch": 1}
