"""Router.open decision paths, pinned against mutants that survived
`make paper-mutation` (permits, phase order, hosted filter, error text)."""

import asyncio

import pytest

from gateway.errors import NoBackendAvailable, UpstreamError
from tests.test_router import OK, FakeAdapter, _req, _router, backend


class RecordingAdapter(FakeAdapter):
    def __init__(self, script):
        super().__init__(script)
        self.seen = []

    async def stream_chat(self, req, upstream_model):
        self.seen.append((req, upstream_model))
        async for e in super().stream_chat(req, upstream_model):
            yield e


def half_open(rt):
    for _ in range(rt.breaker.failure_threshold):
        rt.breaker.on_failure(rt.breaker.acquire())
    rt.breaker.on_health_ok()
    assert rt.breaker.snapshot()["state"] == "half_open"


async def test_hosted_backends_are_used_by_default_and_filtered_on_request():
    cloud = backend("cloud", 0, 0, kind="openai")
    cloud.hosted = True
    r, rts = _router(cloud)
    rts["cloud"].adapter = FakeAdapter(OK)
    h = await r.open(_req(), "local")
    assert h.backend == "cloud" and h.hosted
    await h.aclose()
    with pytest.raises(NoBackendAvailable) as info:
        await r.open(_req(), "local", allow_hosted=False)
    assert info.value.message == (
        "no healthy backend available for model 'local': no configured backend serves this model"
    )


async def test_unknown_model_names_the_model():
    r, _ = _router(backend("a", 0, 0))
    with pytest.raises(NoBackendAvailable) as info:
        await r.open(_req(), "nope")
    assert "'nope'" in info.value.message
    assert info.value.status_code == 503


async def test_adapter_receives_the_request_and_mapped_model():
    r, rts = _router(backend("a", 0, 0))
    rts["a"].adapter = RecordingAdapter(OK)
    req = _req()
    h = await r.open(req, "local")
    assert rts["a"].adapter.seen == [(req, "m")]
    assert h.queue_wait_s == 0.0
    assert h.fallback_from == []
    await h.aclose()


async def test_open_circuit_then_saturated_then_free_skips_to_the_free_one():
    r, rts = _router(backend("a", 0, 0), backend("b", 1, 1), backend("c", 2, 0))
    for _ in range(10):
        rts["a"].breaker.on_failure(rts["a"].breaker.acquire())
    assert await rts["b"].admission.try_acquire()  # b is full
    for rt in rts.values():
        rt.adapter = FakeAdapter(OK)
    h = await r.open(_req(), "local")
    assert h.backend == "c" and h.queue_wait_s == 0.0
    assert rts["a"].adapter.calls == 0 and rts["b"].adapter.calls == 0
    await h.aclose()


async def test_saturated_half_open_backend_gives_its_probe_back():
    r, rts = _router(backend("a", 0, 1), backend("b", 1, 0))
    half_open(rts["a"])
    assert await rts["a"].admission.try_acquire()  # a is full
    rts["a"].adapter = FakeAdapter(OK)
    rts["b"].adapter = FakeAdapter(OK)
    h = await r.open(_req(), "local")
    assert h.backend == "b"
    assert rts["a"].breaker._probes_inflight == 0
    assert rts["a"].breaker.acquire() == "probe"  # still available for a real probe
    await h.aclose()


async def test_successful_probe_closes_the_breaker_and_frees_the_probe():
    r, rts = _router(backend("a", 0, 0))
    half_open(rts["a"])
    rts["a"].adapter = FakeAdapter(OK)
    h = await r.open(_req(), "local")
    assert h.permit == "probe"
    await h.success()
    await h.aclose()
    assert rts["a"].breaker.snapshot()["state"] == "closed"
    assert rts["a"].breaker._probes_inflight == 0


async def test_failed_probe_reopens_the_breaker_immediately():
    r, rts = _router(backend("a", 0, 0), backend("b", 1, 0))
    half_open(rts["a"])
    rts["a"].adapter = FakeAdapter([UpstreamError("x", kind="connect")])
    rts["b"].adapter = FakeAdapter(OK)
    h = await r.open(_req(), "local")
    assert h.backend == "b" and h.fallback_from == ["a:connect"]
    assert rts["a"].breaker.snapshot()["state"] == "open"
    assert rts["a"].breaker._probes_inflight == 0
    assert rts["a"].admission.active == 0
    await h.aclose()


async def test_phase_two_queue_reports_fallbacks_and_wait():
    a = backend("a", 0, 1, admission="queue")
    r, rts = _router(a, backend("b", 1, 0))
    r.admission_timeout_s = 1.0
    rts["a"].adapter = FakeAdapter(OK)
    rts["b"].adapter = FakeAdapter([UpstreamError("x", kind="upstream_5xx")])
    first = await r.open(_req(), "local")  # takes a's only slot
    assert first.backend == "a"

    async def finish():
        await asyncio.sleep(0.03)
        await first.success()
        await first.aclose()

    t = asyncio.create_task(finish())
    second = await r.open(_req(), "local")  # b fails in phase 1, a queues in phase 2
    await t
    assert second.backend == "a"
    assert second.fallback_from == ["b:upstream_5xx"]
    assert second.queue_wait_s > 0
    await second.aclose()


async def test_no_backend_detail_lists_the_last_four_errors():
    cfgs = [backend(f"b{i}", i, 0) for i in range(5)]
    r, rts = _router(*cfgs)
    for i in range(5):
        rts[f"b{i}"].adapter = FakeAdapter([UpstreamError("x", kind=f"k{i}")])
    with pytest.raises(NoBackendAvailable) as info:
        await r.open(_req(), "local")
    assert info.value.message.endswith(": b1:k1, b2:k2, b3:k3, b4:k4")
    assert "'local'" in info.value.message


async def test_all_circuits_open_message():
    r, rts = _router(backend("a", 0, 0))
    for _ in range(10):
        rts["a"].breaker.on_failure(rts["a"].breaker.acquire())
    rts["a"].adapter = FakeAdapter(OK)
    with pytest.raises(NoBackendAvailable) as info:
        await r.open(_req(), "local")
    assert info.value.message.endswith(": all circuits open or saturated")
