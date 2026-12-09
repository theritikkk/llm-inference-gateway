import asyncio

from gateway.cache.flight import MemoryFlight


async def test_memory_flight_leader_then_follower():
    fl = MemoryFlight(True)
    key = "k1"

    async def no_entry():
        return None

    t1 = await fl.join(key, 1.0, no_entry)
    assert t1.leader

    async def recheck():
        return "entry"

    follower = asyncio.create_task(fl.join(key, 1.0, recheck))
    await asyncio.sleep(0.01)  # let the follower park on the lock
    await fl.release(t1)
    t2 = await follower
    assert not t2.leader
    assert t2.entry == "entry"


async def test_memory_flight_timeout_becomes_leader():
    fl = MemoryFlight(True)

    async def no_entry():
        return None

    t1 = await fl.join("k", 0.05, no_entry)
    assert t1.leader
    t2 = await fl.join("k", 0.05, no_entry)
    assert t2.leader
    assert t2.timed_out
    await fl.release(t1)
    await fl.release(t2)


async def test_memory_flight_disabled_always_leader():
    fl = MemoryFlight(False)

    async def no_entry():
        return None

    t = await fl.join("k", 1.0, no_entry)
    assert t.leader


async def test_memory_flight_recheck_none_becomes_leader():
    fl = MemoryFlight(True)

    async def recheck():
        return None

    t1 = await fl.join("k", 1.0, recheck)
    t2 = await fl.join("k", 1.0, recheck)
    assert t1.leader
    assert t2.leader  # failover path
    await fl.release(t1)
    await fl.release(t2)


async def test_concurrent_joins_coalesce():
    fl = MemoryFlight(True)

    async def no_entry():
        return None

    async def leader():
        t = await fl.join("k", 1.0, no_entry)
        await asyncio.sleep(0.05)
        await fl.release(t)
        return "upstream"

    async def follower():
        async def recheck():
            return "cached"

        t = await fl.join("k", 1.0, recheck)
        return t

    results = await asyncio.gather(leader(), follower(), follower())
    assert results[0] == "upstream"
    assert results[1].entry == "cached"
    assert results[2].entry == "cached"


# --- RedisFlight (needs redis on 6390; CI provides it) ----------------------

import os
import socket

import pytest


def _redis_up() -> bool:
    try:
        socket.create_connection(("127.0.0.1", 6390), timeout=0.3).close()
        return True
    except OSError:
        return False


redis_only = pytest.mark.skipif(not _redis_up(), reason="redis not running on 6390")


@pytest.fixture
async def redis_flight():
    from redis.asyncio import Redis

    from gateway.cache.flight import RedisFlight

    client = Redis.from_url(os.environ.get("GATEWAY_REDIS_URL", "redis://127.0.0.1:6390/0"))
    prefix = f"test:flight:{os.getpid()}"
    yield RedisFlight(client, prefix=prefix), client
    keys = [k async for k in client.scan_iter(f"{prefix}:*")]
    if keys:
        await client.delete(*keys)
    await client.aclose()


@redis_only
async def test_redis_flight_leader_follower(redis_flight):
    fl, _ = redis_flight

    async def none():
        return None

    leader = await fl.join("k", 1.0, none)
    assert leader.leader and leader.token

    async def populated():
        return "entry"

    follower = await fl.join("k", 1.0, populated, poll_s=0.01)
    assert not follower.leader
    assert follower.entry == "entry"
    await fl.release(leader)


@redis_only
async def test_redis_flight_takeover_after_leader_vanishes(redis_flight):
    fl, client = redis_flight

    async def none():
        return None

    leader = await fl.join("k2", 1.0, none)
    await client.delete(leader.key)  # leader crashed and its TTL expired
    t = await fl.join("k2", 1.0, none, poll_s=0.01)
    assert t.leader and not t.timed_out
    assert t.token != leader.token
    await fl.release(t)


@redis_only
async def test_redis_flight_stale_leader_does_not_delete_new_lock(redis_flight):
    fl, client = redis_flight

    async def none():
        return None

    stale = await fl.join("k3", 1.0, none)
    await client.delete(stale.key)
    fresh = await fl.join("k3", 1.0, none)
    assert fresh.leader
    await fl.release(stale)  # must be a no-op: the lock now belongs to `fresh`
    assert await client.get(fresh.key) == fresh.token.encode()
    await fl.release(fresh)
    assert not await client.exists(fresh.key)


@redis_only
async def test_redis_flight_waiter_times_out_as_leader(redis_flight):
    fl, client = redis_flight

    async def none():
        return None

    leader = await fl.join("k4", 1.0, none)
    t = await fl.join("k4", 0.05, none, poll_s=0.01)
    assert t.leader and t.timed_out and not t.token
    await fl.release(t)  # no lock held, so the leader's lock survives
    assert await client.exists(leader.key)
    await fl.release(leader)
