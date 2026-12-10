"""SemanticCache.lookup_vector decision table, against a scripted store.

Written to kill the mutants that survived `make paper-mutation` in
lookup_vector: every branch, boundary and returned field is pinned here.
"""

import time

import numpy as np
import pytest

from gateway.cache import SemanticCache
from gateway.cache.store import CacheEntry
from gateway.metrics import GatewayMetrics
from gateway.stats import Stats
from tests.conftest import make_batcher, make_settings

VEC = np.ones(4, dtype=np.float32) / 2


def entry(i: str, text: str) -> CacheEntry:
    now = time.time()
    return CacheEntry(i, text, f"answer {i}", "stop", 1, 1, "b", "m", now, now + 60)


class FakeStore:
    def __init__(self, cands, docs, *, fail_candidates=False, fail_docs=False):
        self.cands = cands
        self.docs = {d.id: d for d in docs}
        self.fail_candidates = fail_candidates
        self.fail_docs = fail_docs
        self.fetched: list[list[str]] = []
        self.limit: int | None = None

    async def candidates(self, ns, vec, limit):
        self.limit = limit
        if self.fail_candidates:
            raise ConnectionError("redis down")
        return self.cands

    async def get_many(self, ns, ids):
        self.fetched.append(list(ids))
        if self.fail_docs:
            raise ConnectionError("redis down")
        return [self.docs[i] for i in ids if i in self.docs]


def make(store, *, threshold=0.84, margin=0.0, candidates=5):
    settings = make_settings(
        cache_threshold=threshold, cache_ambiguity_margin=margin, cache_candidates=candidates
    )
    metrics = GatewayMetrics(True)
    stats = Stats()
    cache = SemanticCache(settings, store, make_batcher({}), metrics, stats)
    return cache, metrics, stats


def events(metrics, result):
    return metrics.cache_events.labels(result=result)._value.get()


async def test_store_error_is_reported_not_raised():
    cache, metrics, stats = make(FakeStore([], [], fail_candidates=True))
    r = await cache.lookup_vector("ns", "q", VEC)
    assert (r.result, r.reason, r.entry) == ("error", "store_error", None)
    assert r.vector is VEC
    assert stats.snapshot()["counters"]["cache_errors"] == 1
    assert events(metrics, "error") == 1 and events(metrics, "miss") == 0


async def test_empty_store_is_a_miss_with_reason_empty():
    store = FakeStore([], [])
    cache, metrics, _ = make(store, candidates=7)
    r = await cache.lookup_vector("ns", "q", VEC)
    assert (r.result, r.reason, r.similarity) == ("miss", "empty", None)
    assert r.vector is VEC
    assert store.limit == 7
    assert store.fetched == []
    assert events(metrics, "miss") == 1


@pytest.mark.parametrize(("sim", "hit"), [(0.84, True), (0.8399, False), (0.95, True)])
async def test_threshold_boundary_is_inclusive(sim, hit):
    store = FakeStore([("a", sim)], [entry("a", "what is redis")])
    cache, metrics, _ = make(store)
    r = await cache.lookup_vector("ns", "what is redis", VEC)
    assert r.hit is hit
    assert r.similarity == pytest.approx(sim)
    assert r.nearest_id == "a"
    if hit:
        assert (r.result, r.reason, r.entry.id) == ("hit", "semantic", "a")
        assert events(metrics, "hit") == 1 and events(metrics, "miss") == 0
    else:
        assert (r.result, r.reason, r.entry) == ("miss", "below_threshold", None)
        assert events(metrics, "miss") == 1 and events(metrics, "hit") == 0


async def test_only_top_three_candidates_are_fetched():
    cands = [(c, 0.99 - i * 0.01) for i, c in enumerate("abcde")]
    store = FakeStore(cands, [entry(c, "same text") for c in "abcde"])
    cache, _, _ = make(store)
    r = await cache.lookup_vector("ns", "same text", VEC)
    assert store.fetched == [["a", "b", "c"]]
    assert r.entry.id == "a"
    assert r.second_similarity == pytest.approx(0.98)


async def test_doc_fetch_failure_is_a_miss_that_keeps_similarity():
    store = FakeStore([("a", 0.95), ("b", 0.90)], [], fail_docs=True)
    cache, metrics, _ = make(store)
    r = await cache.lookup_vector("ns", "q", VEC)
    assert (r.result, r.reason) == ("miss", "below_threshold")
    assert r.similarity == pytest.approx(0.95)
    assert r.second_similarity == pytest.approx(0.90)
    assert r.nearest_id == "a"
    assert r.lookup_ms >= 0
    assert events(metrics, "miss") == 1


async def test_guard_rejected_best_falls_through_to_next_candidate():
    store = FakeStore(
        [("a", 0.97), ("b", 0.90)],
        [entry("a", "how do i disable logging"), entry("b", "how do i enable logging")],
    )
    cache, metrics, _ = make(store)
    r = await cache.lookup_vector("ns", "how do i enable logging", VEC)
    assert r.result == "hit" and r.entry.id == "b"
    assert events(metrics, "guard_reject") == 1


async def test_guard_reason_survives_a_below_threshold_runner_up():
    store = FakeStore(
        [("a", 0.97), ("b", 0.50)],
        [entry("a", "how do i disable logging"), entry("b", "how do i enable logging")],
    )
    cache, metrics, _ = make(store)
    r = await cache.lookup_vector("ns", "how do i enable logging", VEC)
    assert r.result == "miss"
    assert r.reason == "antonym_mismatch"
    assert events(metrics, "guard_reject") == 1 and events(metrics, "miss") == 1


async def test_all_candidates_guard_rejected_reports_last_guard():
    store = FakeStore(
        [("a", 0.97), ("b", 0.96)],
        [entry("a", "how do i disable logging"), entry("b", "how do i disable logging now")],
    )
    cache, metrics, _ = make(store)
    r = await cache.lookup_vector("ns", "how do i enable logging", VEC)
    assert (r.result, r.reason) == ("miss", "antonym_mismatch")
    assert events(metrics, "guard_reject") == 2


# Binary-exact values (threshold 0.5) so the boundaries are not float noise.
@pytest.mark.parametrize(
    ("margin", "best", "second", "want"),
    [
        (0.25, 0.875, 0.75, "ambiguous"),  # close runner-up above threshold
        (0.25, 0.875, 0.625, "hit"),  # gap == margin: not ambiguous
        (0.25, 0.625, 0.375, "hit"),  # runner-up below threshold
        (0.25, 0.625, 0.5, "ambiguous"),  # runner-up exactly at threshold counts
        (0.0, 0.875, 0.875, "hit"),  # margin disabled
    ],
)
async def test_ambiguity_margin(margin, best, second, want):
    store = FakeStore(
        [("a", best), ("b", second)], [entry("a", "what is redis"), entry("b", "what is redis")]
    )
    cache, metrics, _ = make(store, threshold=0.5, margin=margin)
    r = await cache.lookup_vector("ns", "what is redis", VEC)
    if want == "ambiguous":
        assert (r.result, r.reason, r.entry) == ("miss", "ambiguous", None)
        assert events(metrics, "ambiguous") == 1
    else:
        assert r.result == "hit" and r.entry.id == "a"
        assert events(metrics, "ambiguous") == 0


async def test_single_candidate_has_no_second_similarity():
    store = FakeStore([("a", 0.95)], [entry("a", "what is redis")])
    cache, _, _ = make(store, margin=0.5)
    r = await cache.lookup_vector("ns", "what is redis", VEC)
    assert r.result == "hit"
    assert r.second_similarity is None


async def test_missing_doc_for_a_candidate_is_skipped():
    # Candidate "a" expired between the vector search and the doc fetch.
    store = FakeStore([("a", 0.97), ("b", 0.90)], [entry("b", "what is redis")])
    cache, _, _ = make(store)
    r = await cache.lookup_vector("ns", "what is redis", VEC)
    assert r.result == "hit" and r.entry.id == "b"


async def test_similarity_histogram_records_hit_and_miss():
    store = FakeStore([("a", 0.95)], [entry("a", "what is redis")])
    cache, metrics, _ = make(store)
    await cache.lookup_vector("ns", "what is redis", VEC)
    hit_sum = metrics.cache_similarity.labels(result="hit")._sum.get()
    miss_sum = metrics.cache_similarity.labels(result="miss")._sum.get()
    assert hit_sum == pytest.approx(0.95) and miss_sum == pytest.approx(0.95)


async def test_negative_similarity_is_clamped_in_histogram():
    store = FakeStore([("a", -0.3)], [entry("a", "x")])
    cache, metrics, _ = make(store)
    r = await cache.lookup_vector("ns", "x", VEC)
    assert r.result == "miss"
    assert metrics.cache_similarity.labels(result="miss")._sum.get() == 0.0
