"""Confirm, on the router as it is, the problems found by reading the code.

Runs the real `gateway.router.Router` with in-process fake adapters (the same
helpers the unit tests use), so each check is deterministic and needs no
network. Prints one JSON line per check: what was expected, what happened.

    PYTHONPATH=src:. python experiments/overload_queue/confirm_router.py
"""

from __future__ import annotations

import asyncio
import json
import time

from gateway.errors import NoBackendAvailable
from tests.test_router import OK, FakeAdapter, _req, _router, backend


def report(check: str, confirmed: bool, **facts) -> None:
    print(json.dumps({"check": check, "confirmed": confirmed, **facts}))


async def hold(r, model="local"):
    h = await r.open(_req(), model)
    return h


async def spill_backend_waits() -> None:
    """2: a backend configured admission="spill" still queues in phase 2."""
    r, rts = _router(backend("a", 0, 1, admission="spill"))
    r.admission_timeout_s = 0.3
    rts["a"].adapter = FakeAdapter(OK)
    first = await hold(r)
    t = time.perf_counter()
    try:
        await r.open(_req(), "local")
        outcome = "served"
    except NoBackendAvailable:
        outcome = "503"
    waited = time.perf_counter() - t
    await first.aclose()
    report(
        "2_spill_mode_waits",
        waited >= 0.25,
        admission="spill",
        waited_s=round(waited, 3),
        outcome=outcome,
    )


async def timeout_per_backend_adds_up() -> None:
    """3: with two full backends the waits run one after the other."""
    r, rts = _router(backend("a", 0, 1, admission="queue"), backend("b", 1, 1, admission="queue"))
    r.admission_timeout_s = 0.3
    for n in ("a", "b"):
        rts[n].adapter = FakeAdapter(OK)
    ha, hb = await hold(r), await hold(r)
    t = time.perf_counter()
    try:
        await r.open(_req(), "local")
    except NoBackendAvailable as exc:
        retry_after = exc.headers.get("retry-after")
        status = exc.status_code
    waited = time.perf_counter() - t
    await ha.aclose()
    await hb.aclose()
    report(
        "3_wait_is_per_backend",
        waited >= 0.55,
        timeout_per_backend_s=0.3,
        backends=2,
        total_wait_s=round(waited, 3),
    )
    report("4_503_has_no_retry_after", retry_after is None, status=status, retry_after=retry_after)


async def unbounded_waiters() -> None:
    """1: any number of requests can wait (no cap)."""
    r, rts = _router(backend("a", 0, 1, admission="queue"))
    r.admission_timeout_s = 5
    rts["a"].adapter = FakeAdapter(OK)
    first = await hold(r)
    tasks = [asyncio.create_task(r.open(_req(), "local")) for _ in range(1000)]
    await asyncio.sleep(0.2)
    waiting = sum(1 for t in tasks if not t.done())
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await first.aclose()
    report("1_no_cap_on_waiters", waiting == 1000, waiting_after_0_2s=waiting)


async def barging() -> None:
    """6: a new arrival takes a freed slot ahead of a request already waiting."""
    r, rts = _router(backend("a", 0, 1, admission="queue"))
    r.admission_timeout_s = 2
    rts["a"].adapter = FakeAdapter(OK)
    first = await hold(r)
    order: list[str] = []

    async def opener(tag: str):
        h = await r.open(_req(), "local")
        order.append(tag)
        await asyncio.sleep(0.05)
        await h.aclose()

    old = asyncio.create_task(opener("waiting_since_t0"))
    await asyncio.sleep(0.1)  # `old` is now waiting in phase 2
    # The slot frees and, in the same event-loop tick, a new request arrives:
    # both are runnable before the woken waiter gets to run again.
    rel = asyncio.create_task(first.aclose())
    new = asyncio.create_task(opener("arrived_now"))
    await asyncio.gather(rel, old, new)
    report("6_new_arrival_jumps_queue", order[0] == "arrived_now", served_order=order)


async def cancelled_waiter_keeps_probe() -> None:
    """8: a waiter cancelled in half-open state does not return its probe permit."""
    from tests.test_router_open import half_open

    r, rts = _router(backend("a", 0, 1, admission="queue"))
    r.admission_timeout_s = 5
    rts["a"].adapter = FakeAdapter(OK)
    rt = rts["a"]
    rt.admission.active = 1  # slot taken (by a request already running)
    half_open(rt)
    before = rt.breaker._probes_inflight
    t = asyncio.create_task(r.open(_req(), "local"))
    await asyncio.sleep(0.1)  # waiting, holding a probe permit
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    after = rt.breaker._probes_inflight
    report(
        "8_cancelled_waiter_leaks_probe",
        after > before,
        probes_before=before,
        probes_after_cancel=after,
        half_open_probe_limit=rt.breaker.half_open_probes,
    )


async def main() -> None:
    await unbounded_waiters()
    await spill_backend_waits()
    await timeout_per_backend_adds_up()
    await barging()
    await cancelled_waiter_keeps_probe()


if __name__ == "__main__":
    asyncio.run(main())
