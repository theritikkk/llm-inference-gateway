"""RedisStore paths the basic Redis tests do not reach: vector candidates,
eviction, alias delete, cross-namespace counts and the global flush barrier.

These use Redis database 1 so the global flush cannot touch a gateway or a
benchmark that is using database 0 on the same server.
"""

from __future__ import annotations

import time
import uuid

import numpy as np
import pytest

from gateway.cache import AliasPointer
from gateway.cache.store import CacheEntry
from tests.conftest import unit
from tests.redis_util import requires_redis

ISOLATED_URL = "redis://127.0.0.1:6390/1"


def entry(eid: str) -> CacheEntry:
    now = time.time()
    return CacheEntry(
        id=eid,
        text=f"text {eid}",
        response=f"answer {eid}",
        finish_reason="stop",
        prompt_tokens=1,
        completion_tokens=2,
        backend="b",
        model="m",
        created_at=now,
        expires_at=now + 3600,
    )


@pytest.fixture
async def store():
    from gateway.cache import RedisStore

    s = RedisStore(ISOLATED_URL, max_entries=3, ttl_s=3600, socket_timeout_s=2.0)
    await s.client.flushdb()
    yield s
    await s.client.flushdb()
    await s.close()


@requires_redis
async def test_candidates_are_ranked_by_cosine_and_skip_other_dims(store):
    ns = f"ns-{uuid.uuid4().hex[:6]}"
    await store.put(ns, entry("far"), unit(1.2))
    await store.put(ns, entry("near"), unit(0.1))
    await store.put(ns, entry("mid"), unit(0.6))
    # A vector of another dimension (an embedder change) must never be scored.
    await store.client.hset(store._keys(ns)[1], "mid", np.ones(4, np.float32).tobytes())
    got = await store.candidates(ns, unit(0.0), limit=10)
    assert [i for i, _ in got] == ["near", "far"]
    assert got[0][1] > got[1][1]
    assert await store.candidates("empty-ns", unit(0.0), limit=10) == []


@requires_redis
async def test_put_evicts_oldest_beyond_max_entries(store):
    ns = "evict"
    for i in range(5):
        e = entry(f"e{i}")
        e.created_at += i  # strictly increasing insertion order
        assert await store.put(ns, e, unit(0.1 * i))
    assert await store.count(ns) == 3
    kept = await store.get_many(ns, ["e0", "e1", "e2", "e3", "e4"])
    assert sorted(e.id for e in kept) == ["e2", "e3", "e4"]


@requires_redis
async def test_delete_alias_and_counts_across_namespaces(store):
    await store.put("a", entry("x"), unit(0.0))
    await store.put("b", entry("y"), unit(0.0))
    await store.put_alias("a", "q", AliasPointer("x", 0.9), ttl_s=60)
    assert await store.count_all() == 2
    assert await store.alias_count_all() == 1
    assert await store.delete_alias("a", "q")
    assert not await store.delete_alias("a", "q")
    assert await store.alias_count_all() == 0


@requires_redis
async def test_global_flush_removes_everything_and_fences_stale_writers(store):
    await store.put("a", entry("x"), unit(0.0))
    await store.put("b", entry("y"), unit(0.0))
    stale = await store.generation("a")
    assert await store.flush(None) == 2
    assert await store.count_all() == 0
    # A write that captured its generation before the flush is rejected.
    assert not await store.put("a", entry("late"), unit(0.0), generation=stale)
    assert not await store.put_alias(
        "a", "q", AliasPointer("late", 0.9), ttl_s=60, generation=stale
    )
    assert await store.count_all() == 0
    # The flush lock is released, so new writes go through.
    assert await store.put("a", entry("fresh"), unit(0.0))
    assert await store.global_generation() >= 1
