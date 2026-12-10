"""Single-flight edge cases (written against the mutants that survived
`make paper-mutation` in MemoryFlight.join / RedisFlight.join)."""

import asyncio

import pytest

from gateway.cache.flight import MemoryFlight, RedisFlight
from tests.redis_util import REDIS_URL, requires_redis


async def none():
    return None


async def test_memory_timed_out_waiter_does_not_release_the_leaders_lock():
    fl = MemoryFlight()
    leader = await fl.join("k", 1.0, none)
    late = await fl.join("k", 0.01, none)
    assert late.leader and late.timed_out
    await fl.release(late)  # holds no lock: must not free the leader's
    third = asyncio.create_task(fl.join("k", 0.2, none))
    await asyncio.sleep(0.05)
    assert not third.done(), "a timed-out waiter's release let a new leader in"
    await fl.release(leader)
    t = await third
    assert t.leader and not t.timed_out
    await fl.release(t)


async def test_memory_follower_releases_lock_for_the_next_caller():
    fl = MemoryFlight()
    leader = await fl.join("k", 1.0, none)

    async def populated():
        return "entry"

    waiter = asyncio.create_task(fl.join("k", 1.0, populated))
    await asyncio.sleep(0.01)
    await fl.release(leader)
    w = await waiter
    assert not w.leader and w.entry == "entry" and w.waited_s > 0 and w.key == "k"
    # The follower gave the lock back, so the next caller leads at once.
    nxt = await asyncio.wait_for(fl.join("k", 1.0, none), 0.1)
    assert nxt.leader and not nxt.timed_out and nxt.waited_s == 0.0


async def test_memory_failover_leader_holds_the_lock():
    fl = MemoryFlight()
    leader = await fl.join("k", 1.0, none)
    waiter = asyncio.create_task(fl.join("k", 1.0, none))
    await asyncio.sleep(0.01)
    await fl.release(leader)  # released without populating
    w = await waiter
    assert w.leader and not w.timed_out and w.waited_s > 0
    blocked = asyncio.create_task(fl.join("k", 0.05, none))
    t = await blocked
    assert t.timed_out, "failover leader must hold the lock"
    await fl.release(w)


async def test_memory_release_by_follower_or_disabled_is_a_no_op():
    fl = MemoryFlight()
    leader = await fl.join("k", 1.0, none)

    async def populated():
        return "x"

    waiter = asyncio.create_task(fl.join("k", 1.0, populated))
    await asyncio.sleep(0.01)
    await fl.release(leader)
    w = await waiter
    await fl.release(w)  # not a leader: nothing to release
    off = MemoryFlight(enabled=False)
    t = await off.join("k", 1.0, none)
    assert t.leader and t.key == "k"
    await off.release(t)


async def test_memory_prunes_unlocked_keys_past_ten_thousand():
    fl = MemoryFlight()
    held = await fl.join("held", 1.0, none)
    for i in range(10_001):
        t = await fl.join(f"k{i}", 1.0, none)
        await fl.release(t)
    # The sweep ran when the dict passed 10,000 keys; only the held lock and
    # the one key created after the sweep remain.
    assert set(fl._locks) == {"held", "k10000"}
    assert fl._locks["held"].locked()
    await fl.release(held)


@pytest.fixture
async def redis_client():
    from redis.asyncio import Redis

    client = Redis.from_url(REDIS_URL)
    yield client
    keys = [k async for k in client.scan_iter("test:edges:*")]
    if keys:
        await client.delete(*keys)
    await client.aclose()


@requires_redis
async def test_redis_lock_ttl_and_token(redis_client):
    fl = RedisFlight(redis_client, prefix="test:edges")
    t = await fl.join("ttl", 2.0, none)
    assert t.leader and t.key == "test:edges:ttl"
    assert await redis_client.get(t.key) == t.token.encode()
    pttl = await redis_client.pttl(t.key)
    assert 11_000 < pttl <= 12_000  # (timeout + 10) s
    await fl.release(t)
    assert not await redis_client.exists(t.key)


@requires_redis
async def test_redis_waiter_takes_over_mid_wait(redis_client):
    fl = RedisFlight(redis_client, prefix="test:edges")
    leader = await fl.join("takeover", 1.0, none)
    waiter = asyncio.create_task(fl.join("takeover", 1.0, none, poll_s=0.01))
    await asyncio.sleep(0.05)
    await redis_client.delete(leader.key)  # leader crashed, TTL gone
    t = await waiter
    assert t.leader and not t.timed_out and t.waited_s > 0
    assert t.token and t.token != leader.token
    assert await redis_client.get(t.key) == t.token.encode()
    pttl = await redis_client.pttl(t.key)
    assert 0 < pttl <= 1_000  # takeover lock lives for timeout_s only
    await fl.release(t)
    assert not await redis_client.exists(t.key)


@requires_redis
async def test_redis_follower_reports_wait_and_release_is_a_no_op(redis_client):
    fl = RedisFlight(redis_client, prefix="test:edges")
    leader = await fl.join("follow", 1.0, none)
    calls = 0

    async def later():
        nonlocal calls
        calls += 1
        return "entry" if calls >= 3 else None

    w = await fl.join("follow", 1.0, later, poll_s=0.01)
    assert not w.leader and w.entry == "entry" and calls == 3
    assert w.waited_s >= 0.03 and w.key == leader.key
    await fl.release(w)
    assert await redis_client.exists(leader.key)
    await fl.release(leader)


@requires_redis
async def test_redis_timeout_respects_deadline(redis_client):
    fl = RedisFlight(redis_client, prefix="test:edges")
    leader = await fl.join("deadline", 5.0, none)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    t = await fl.join("deadline", 0.1, none, poll_s=0.01)
    assert t.timed_out and t.leader and not t.token and t.entry is None
    assert 0.09 <= loop.time() - t0 < 0.5
    assert 0.09 <= t.waited_s < 0.5
    await fl.release(leader)


@requires_redis
async def test_redis_disabled_and_release_errors_are_swallowed(redis_client):
    off = RedisFlight(redis_client, prefix="test:edges", enabled=False)
    t = await off.join("x", 1.0, none)
    assert t.leader and not t.token
    assert not await redis_client.exists("test:edges:x")

    class Broken:
        async def eval(self, *a):
            raise ConnectionError("down")

    fl = RedisFlight(Broken(), prefix="test:edges")
    from gateway.cache.flight import FlightTicket

    await fl.release(FlightTicket(leader=True, key="k", token="t"))  # must not raise
