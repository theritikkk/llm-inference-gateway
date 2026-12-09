"""HostedBudget: the in-process ceiling on paid-backend calls."""

from __future__ import annotations

import asyncio

from gateway.ratelimit import HostedBudget


async def test_reserve_stops_at_cap_and_refund_frees_a_slot():
    b = HostedBudget()
    assert await b.reserve("t", 2)
    assert await b.reserve("t", 2)
    assert not await b.reserve("t", 2)
    assert await b.used("t") == 2
    await b.refund("t")
    assert await b.used("t") == 1
    assert await b.reserve("t", 2)


async def test_zero_cap_means_unlimited_and_tenants_are_separate():
    b = HostedBudget()
    assert all([await b.reserve("t", 0) for _ in range(5)])
    assert await b.allow("t", 0)
    assert await b.reserve("a", 1)
    assert await b.reserve("b", 1)
    assert await b.used("nobody") == 0
    await b.refund("nobody")  # refunding an unknown tenant is a no-op


async def test_reserve_is_atomic_under_concurrency():
    b = HostedBudget()
    results = await asyncio.gather(*(b.reserve("t", 3) for _ in range(20)))
    assert sum(results) == 3


async def test_allow_and_record():
    b = HostedBudget()
    assert await b.allow("t", 1)
    await b.record("t")
    assert not await b.allow("t", 1)
    assert await b.used("t") == 1
