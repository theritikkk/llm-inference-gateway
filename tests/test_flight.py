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
