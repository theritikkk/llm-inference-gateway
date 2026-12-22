"""Bounded FIFO admission: queue cap, one shared deadline, spill that never
waits, hand-off fairness, cancellation, slot release after errors, the
Retry-After estimate, and the client-disconnect cancel (experiment 1)."""

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

from gateway.config import BackendConfig, ConfigError
from gateway.errors import NoBackendAvailable, UpstreamError
from gateway.main import ClientGone, _unless_disconnected
from gateway.metrics import GatewayMetrics
from gateway.router import Admission, QueueFull
from gateway.upstream.base import CONNECTION_HEADROOM, connection_limits
from tests.test_router import OK, FakeAdapter, _req, _router, backend
from tests.test_router_open import half_open


def qbackend(name, priority=0, limit=1, max_queue=0, timeout=5.0, admission="queue"):
    b = backend(name, priority, limit, admission=admission)
    b.max_queue = max_queue
    b.queue_timeout_s = timeout
    return b


def metric(r, name, **labels):
    return r.metrics.registry.get_sample_value(name, labels) or 0.0


async def test_full_queue_refuses_at_once_with_retry_after_and_reason():
    r, rts = _router(qbackend("a", limit=1, max_queue=2))
    rts["a"].adapter = FakeAdapter(OK)
    held = await r.open(_req(), "local")
    waiters = [asyncio.create_task(r.open(_req(), "local")) for _ in range(2)]
    await asyncio.sleep(0.01)
    assert rts["a"].admission.waiting == 2
    t = time.perf_counter()
    with pytest.raises(NoBackendAvailable) as info:
        await r.open(_req(), "local")
    assert time.perf_counter() - t < 0.05  # refused without waiting
    assert info.value.status_code == 503
    assert int(info.value.headers["retry-after"]) >= 1
    assert info.value.headers["x-gateway-refusal"] == "queue_full"
    assert metric(r, "gateway_admission_refusals_total", backend="a", reason="queue_full") == 1
    for w in waiters:
        w.cancel()
    await asyncio.gather(*waiters, return_exceptions=True)
    await held.aclose()
    assert rts["a"].admission.waiting == 0 and rts["a"].admission.active == 0


async def test_unlimited_queue_is_still_the_default():
    assert BackendConfig.from_dict({"name": "x", "kind": "ollama", "base_url": "u"}).max_queue == 0
    a = Admission(1, "queue")
    assert await a.try_acquire()
    tasks = [asyncio.create_task(a.acquire(5)) for _ in range(500)]
    await asyncio.sleep(0.01)
    assert a.waiting == 500
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert a.waiting == 0 and a.active == 1


async def test_queue_timeout_returns_503_with_reason_and_records_the_wait():
    r, rts = _router(qbackend("a", limit=1, timeout=0.05))
    rts["a"].adapter = FakeAdapter(OK)
    held = await r.open(_req(), "local")
    with pytest.raises(NoBackendAvailable) as info:
        await r.open(_req(), "local")
    assert info.value.headers["x-gateway-refusal"] == "queue_timeout"
    assert "retry-after" in info.value.headers
    assert (
        metric(r, "gateway_backend_queue_wait_seconds_count", backend="a", outcome="timeout") == 1
    )
    assert rts["a"].admission.waiting == 0
    await held.aclose()


async def test_spill_backend_never_waits():
    r, rts = _router(qbackend("a", limit=1, admission="spill"))
    rts["a"].adapter = FakeAdapter(OK)
    held = await r.open(_req(), "local")
    t = time.perf_counter()
    with pytest.raises(NoBackendAvailable) as info:
        await r.open(_req(), "local")
    assert time.perf_counter() - t < 0.05
    assert info.value.headers["x-gateway-refusal"] == "all_busy"
    assert int(info.value.headers["retry-after"]) >= 1
    await held.aclose()


async def test_spill_overflows_to_a_queue_backend_and_waits_only_there():
    r, rts = _router(
        qbackend("local", 0, limit=1, admission="spill"), qbackend("hosted", 1, limit=1)
    )
    for rt in rts.values():
        rt.adapter = FakeAdapter(OK)
    a, b = await r.open(_req(), "local"), await r.open(_req(), "local")
    assert {a.backend, b.backend} == {"local", "hosted"}
    waiter = asyncio.create_task(r.open(_req(), "local"))
    await asyncio.sleep(0.01)
    assert rts["hosted"].admission.waiting == 1 and rts["local"].admission.waiting == 0
    await (a if a.backend == "hosted" else b).aclose()
    h = await waiter
    assert h.backend == "hosted" and h.queue_wait_s > 0
    await h.aclose()
    await (b if a.backend == "hosted" else a).aclose()


async def test_one_deadline_for_all_queues_not_one_per_backend():
    r, rts = _router(qbackend("a", 0, limit=1, timeout=0.2), qbackend("b", 1, limit=1, timeout=0.2))
    for rt in rts.values():
        rt.adapter = FakeAdapter(OK)
    ha, hb = await r.open(_req(), "local"), await r.open(_req(), "local")
    t = time.perf_counter()
    with pytest.raises(NoBackendAvailable):
        await r.open(_req(), "local")
    waited = time.perf_counter() - t
    assert 0.18 < waited < 0.35  # one 0.2 s timeout, not 0.4 s
    await ha.aclose()
    await hb.aclose()


async def test_released_slot_goes_to_the_oldest_waiter_not_a_newcomer():
    r, rts = _router(qbackend("a", limit=1))
    rts["a"].adapter = FakeAdapter(OK)
    first = await r.open(_req(), "local")
    order = []

    async def opener(tag):
        h = await r.open(_req(), "local")
        order.append(tag)
        await asyncio.sleep(0.01)
        await h.aclose()

    old = asyncio.create_task(opener("old"))
    await asyncio.sleep(0.05)
    rel = asyncio.create_task(first.aclose())
    new = asyncio.create_task(opener("new"))  # runnable in the same tick as the release
    await asyncio.gather(rel, old, new)
    assert order == ["old", "new"]


async def test_cancelled_waiter_leaves_the_queue_and_holds_no_probe():
    r, rts = _router(qbackend("a", limit=1))
    rt = rts["a"]
    rt.adapter = FakeAdapter(OK)
    rt.admission.active = 1
    half_open(rt)
    t = asyncio.create_task(r.open(_req(), "local"))
    await asyncio.sleep(0.02)
    assert rt.admission.waiting == 1
    assert rt.breaker._probes_inflight == 0  # waiting does not take the probe
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert rt.admission.waiting == 0 and rt.breaker._probes_inflight == 0
    assert (
        metric(r, "gateway_backend_queue_wait_seconds_count", backend="a", outcome="cancelled") == 1
    )
    await rt.admission.release()
    assert rt.admission.active == 0


async def test_slot_handed_over_at_the_moment_of_cancel_goes_to_the_next_waiter():
    a = Admission(1, "queue")
    assert await a.try_acquire()
    w1 = asyncio.create_task(a.acquire(5))
    w2 = asyncio.create_task(a.acquire(5))
    await asyncio.sleep(0.01)
    await a.release()  # hands the slot to w1 ...
    w1.cancel()  # ... which is cancelled before it runs
    await asyncio.gather(w1, return_exceptions=True)
    assert await asyncio.wait_for(w2, 1) is not None  # w2 got the slot
    assert a.active == 1 and a.waiting == 0


async def test_slot_is_released_after_an_upstream_error_in_the_queue_path():
    r, rts = _router(qbackend("a", limit=1))
    rt = rts["a"]
    rt.adapter = FakeAdapter(OK)
    held = await r.open(_req(), "local")
    rt.adapter = FakeAdapter([UpstreamError("x", kind="upstream_5xx")])
    waiter = asyncio.create_task(r.open(_req(), "local"))
    await asyncio.sleep(0.01)
    await held.aclose()
    with pytest.raises(NoBackendAvailable):
        await waiter
    assert rt.admission.active == 0 and rt.admission.waiting == 0


async def test_thousand_simultaneous_arrivals_respect_limit_and_queue_cap():
    r, rts = _router(qbackend("a", limit=100, max_queue=200, timeout=5))
    rt = rts["a"]
    rt.adapter = FakeAdapter(OK)
    tasks = [asyncio.create_task(r.open(_req(), "local")) for _ in range(1000)]
    await asyncio.sleep(0.2)
    refused = [t for t in tasks if t.done() and isinstance(t.exception(), NoBackendAvailable)]
    opened = [t for t in tasks if t.done() and t.exception() is None]
    assert len(opened) == 100 and len(refused) == 700
    assert rt.admission.active == 100 and rt.admission.waiting == 200
    assert metric(r, "gateway_backend_queue_length", backend="a") == 200
    for t in opened:
        await t.result().aclose()
    await asyncio.sleep(0.05)
    assert rt.admission.waiting == 100  # 100 of the waiters now hold the slots
    for t in tasks:
        if not t.done():
            t.cancel()
    rest = await asyncio.gather(*tasks, return_exceptions=True)
    for h in rest:
        if hasattr(h, "aclose"):
            await h.aclose()
    assert rt.admission.active == 0 and rt.admission.waiting == 0


def test_queue_full_is_raised_without_waiting():
    a = Admission(1, "queue", max_queue=1)

    async def go():
        assert await a.try_acquire()
        w = asyncio.create_task(a.acquire(5))
        await asyncio.sleep(0)
        with pytest.raises(QueueFull):
            await a.acquire(5)
        w.cancel()
        await asyncio.gather(w, return_exceptions=True)

    asyncio.run(go())


def test_wait_estimate_and_retry_after():
    a = Admission(2, "queue")
    a.active = 2
    a._waiters.extend([object(), object(), object()])  # 3 waiting
    a.observe_service(10.0)
    assert a.estimated_wait_s() == pytest.approx((3 + 1) * 10.0 / 2)
    a.observe_service(20.0)
    assert a.service_s == pytest.approx(10.0 + 0.2 * 10.0)  # EWMA
    a._waiters.clear()
    a.active = 0
    assert a.estimated_wait_s() == 0.0


async def test_retry_after_comes_from_the_queue_estimate():
    r, rts = _router(qbackend("a", limit=2, max_queue=1))
    rt = rts["a"]
    rt.adapter = FakeAdapter(OK)
    rt.admission.service_s = 10.0
    hs = [await r.open(_req(), "local") for _ in range(2)]
    w = asyncio.create_task(r.open(_req(), "local"))
    await asyncio.sleep(0.01)
    with pytest.raises(NoBackendAvailable) as info:
        await r.open(_req(), "local")
    # 1 waiting -> (1 + 1) * 10 / 2 = 10 s, stretched by up to 25 %.
    assert 10 <= int(info.value.headers["retry-after"]) <= 13
    w.cancel()
    await asyncio.gather(w, return_exceptions=True)
    for h in hs:
        await h.aclose()


def test_connection_pool_is_sized_to_the_backend():
    b = backend("a", 0, 150)
    lim = connection_limits(b)
    assert lim.max_connections == 150 + CONNECTION_HEADROOM
    assert connection_limits(backend("u", 0, 0)).max_connections is None
    assert isinstance(lim, httpx.Limits)


def test_config_validates_queue_fields():
    raw = {"name": "x", "kind": "openai", "base_url": "u", "max_queue": 5, "queue_timeout_s": 2}
    cfg = BackendConfig.from_dict(raw)
    assert cfg.max_queue == 5 and cfg.queue_timeout_s == 2.0
    with pytest.raises(ConfigError):
        BackendConfig.from_dict({**raw, "max_queue": -1})
    with pytest.raises(ConfigError):
        BackendConfig.from_dict({**raw, "queue_timeout_s": 0})


def _fake_request(disconnect_after: float | None):
    async def receive():
        if disconnect_after is None:
            await asyncio.sleep(3600)
        await asyncio.sleep(disconnect_after)
        return {"type": "http.disconnect"}

    metrics = GatewayMetrics(True)
    return SimpleNamespace(
        receive=receive, app=SimpleNamespace(state=SimpleNamespace(metrics=metrics))
    )


async def test_waiting_request_is_cancelled_when_the_client_disconnects():
    cancelled = asyncio.Event()

    async def opening():
        try:
            await asyncio.sleep(10)  # stands in for a long queue wait
        except asyncio.CancelledError:
            cancelled.set()
            raise

    req = _fake_request(disconnect_after=0.02)
    with pytest.raises(ClientGone):
        await _unless_disconnected(req, opening())
    assert cancelled.is_set()
    m = req.app.state.metrics
    assert m.registry.get_sample_value("gateway_client_gone_before_start_total") == 1


async def test_connected_client_gets_the_result():
    async def opening():
        await asyncio.sleep(0.01)
        return "opened"

    assert await _unless_disconnected(_fake_request(None), opening()) == "opened"
