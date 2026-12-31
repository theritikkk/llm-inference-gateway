import pytest

from gateway.cache import AliasPointer, MemoryStore
from gateway.cache.store import CacheEntry
from tests.conftest import unit


def entry(eid="e1", text="t", response="r"):
    import time

    now = time.time()
    return CacheEntry(
        id=eid,
        text=text,
        response=response,
        finish_reason="stop",
        prompt_tokens=1,
        completion_tokens=2,
        backend="b",
        model="m",
        created_at=now,
        expires_at=now + 3600,
    )


async def test_put_get_many():
    s = MemoryStore(10, 3600)
    e = entry("a")
    await s.put("ns", e, unit(0.0))
    got = await s.get_many("ns", ["a", "missing"])
    assert len(got) == 1
    assert got[0].id == "a"


async def test_lru_eviction():
    s = MemoryStore(2, 3600)
    for i, eid in enumerate(["a", "b", "c"]):
        await s.put("ns", entry(eid, response=str(i)), unit(float(i)))
    ids = [e.id for e in await s.get_many("ns", ["a", "b", "c"])]
    assert "a" not in ids
    assert "b" in ids and "c" in ids


async def test_ttl_expiry():
    s = MemoryStore(10, 3600)
    e = entry("a")
    e.expires_at = 0  # expired
    await s.put("ns", e, unit(0.0))
    # put stores regardless; get_many filters expired
    assert await s.get_many("ns", ["a"]) == []


async def test_alias_roundtrip():
    s = MemoryStore(10, 3600)
    p = AliasPointer(source_id="src", similarity=0.91)
    assert await s.put_alias("ns", "q", p, ttl_s=60)
    assert await s.get_alias("ns", "q") == p
    assert await s.get_alias("ns", "nope") is None


async def test_flush():
    s = MemoryStore(10, 3600)
    await s.put("ns", entry("a"), unit(0.0))
    await s.put_alias("ns", "q", AliasPointer("a", 0.9), ttl_s=60)
    n = await s.flush("ns")
    assert n == 1
    assert await s.get_alias("ns", "q") is None
    await s.put("other", entry("b"), unit(0.0))
    n = await s.flush()
    assert n == 1


async def test_flush_bumps_generation():
    s = MemoryStore(10, 3600)
    before = await s.generation("ns")
    await s.flush("ns")
    after = await s.generation("ns")
    assert after.global_gen == before.global_gen
    assert after.namespace_gen == before.namespace_gen + 1
    await s.flush()
    final = await s.generation("ns")
    assert final.global_gen == after.global_gen + 1


async def test_generation_fence_rejects_stale_put_and_alias():
    s = MemoryStore(10, 3600)
    stale = await s.generation("ns")
    await s.flush("ns")
    assert not await s.put("ns", entry("a"), unit(0.0), generation=stale)
    assert not await s.put_alias("ns", "q", AliasPointer("a", 0.9), ttl_s=60, generation=stale)
    assert await s.count("ns") == 0
    assert await s.alias_count("ns") == 0
    current = await s.generation("ns")
    assert await s.put("ns", entry("b"), unit(0.0), generation=current)
    assert await s.count("ns") == 1


async def test_counts_exclude_aliases():
    s = MemoryStore(10, 3600)
    await s.put("ns", entry("a"), unit(0.0))
    await s.put_alias("ns", "q", AliasPointer("a", 0.9), ttl_s=60)
    assert await s.count("ns") == 1
    assert await s.alias_count("ns") == 1
    assert await s.count_all() == 1
    assert await s.alias_count_all() == 1


async def test_candidates_ranked():
    s = MemoryStore(10, 3600)
    await s.put("ns", entry("near"), unit(0.05))
    await s.put("ns", entry("far"), unit(1.2))
    cands = await s.candidates("ns", unit(0.0), 10)
    assert cands[0][0] == "near"
    assert cands[0][1] > cands[1][1]


# Redis integration: skip if 6390 is not up.
import os

REDIS_URL = os.environ.get("GATEWAY_REDIS_URL", "redis://127.0.0.1:6390/0")


def redis_available() -> bool:
    try:
        import socket

        host, port = "127.0.0.1", 6390
        s = socket.create_connection((host, port), timeout=0.3)
        s.close()
        return True
    except OSError:
        return False


@pytest.mark.skipif(not redis_available(), reason="redis not running on 6390")
async def test_redis_put_get_alias_flush():
    from gateway.cache import RedisStore

    store = RedisStore(REDIS_URL, max_entries=100, ttl_s=3600, socket_timeout_s=2.0)
    ns = "test-ns"
    await store.flush(ns)
    e = entry("r1")
    await store.put(ns, e, unit(0.0))
    got = await store.get_many(ns, ["r1"])
    assert got and got[0].id == "r1"
    p = AliasPointer(source_id="r1", similarity=0.93)
    assert await store.put_alias(ns, "q1", p, ttl_s=60)
    assert await store.get_alias(ns, "q1") == p
    # Primary and alias are separate.
    assert await store.get_many(ns, ["q1"]) == []
    assert await store.count(ns) == 1
    assert await store.alias_count(ns) == 1
    n = await store.flush(ns)
    assert n == 1
    assert await store.count(ns) == 0
    assert await store.alias_count(ns) == 0
    assert await store.get_alias(ns, "q1") is None
    await store.close()


@pytest.mark.skipif(not redis_available(), reason="redis not running on 6390")
async def test_redis_writer_registry_counts_and_expires():
    import uuid

    from gateway.cache import RedisStore

    store = RedisStore(REDIS_URL, max_entries=100, ttl_s=3600, socket_timeout_s=2.0)
    writer_id = f"unit-{uuid.uuid4().hex[:8]}"
    key = store._writer_key(writer_id)
    await store.client.delete(key)
    try:
        await store.writer_add(writer_id, 2, ttl_s=60)
        assert (await store.writers()).get(writer_id) == 2
        await store.writer_add(writer_id, -1, ttl_s=60)
        assert (await store.writers()).get(writer_id) == 1
        await store.writer_add(writer_id, -1, ttl_s=60)
        assert writer_id not in await store.writers()
        # A decrement below zero deletes rather than leaving a stuck key.
        await store.writer_add(writer_id, -1, ttl_s=60)
        assert writer_id not in await store.writers()
    finally:
        await store.client.delete(key)
        await store.close()


@pytest.mark.skipif(not redis_available(), reason="redis not running on 6390")
async def test_redis_generation_fence_is_atomic():
    from gateway.cache import RedisStore

    store = RedisStore(REDIS_URL, max_entries=100, ttl_s=3600, socket_timeout_s=2.0)
    ns = "test-gen-fence"
    await store.flush(ns)
    stale = await store.generation(ns)
    await store.flush(ns)
    assert not await store.put(ns, entry("r2"), unit(0.0), generation=stale)
    assert not await store.put_alias(ns, "q2", AliasPointer("r2", 0.9), ttl_s=60, generation=stale)
    assert await store.count(ns) == 0
    current = await store.generation(ns)
    assert await store.put(ns, entry("r3"), unit(0.0), generation=current)
    assert await store.count(ns) == 1
    await store.flush(ns)
    await store.close()


@pytest.mark.skipif(not redis_available(), reason="redis not running on 6390")
async def test_redis_exact_only_entry_is_never_a_candidate():
    from gateway.cache import RedisStore

    store = RedisStore(REDIS_URL, max_entries=100, ttl_s=3600, socket_timeout_s=2.0)
    ns = "test-ns-exact-only"
    await store.flush(ns)
    try:
        assert await store.put(ns, entry("x1"), None)
        assert await store.put(ns, entry("v1"), unit(0.0))
        assert [e.id for e in await store.get_many(ns, ["x1"])] == ["x1"]
        assert [i for i, _ in await store.candidates(ns, unit(0.0), 10)] == ["v1"]
        assert await store.count(ns) == 2
    finally:
        await store.flush(ns)
        await store.close()
