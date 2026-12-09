import asyncio

import pytest

from gateway.config import BackendConfig
from gateway.errors import NoBackendAvailable, UpstreamError
from gateway.metrics import GatewayMetrics
from gateway.router import Admission, Router
from tests.conftest import make_settings


def backend(name, priority, max_concurrency, kind="ollama", admission="spill"):
    return BackendConfig(
        name=name,
        kind=kind,
        base_url="http://127.0.0.1:1",  # nothing listens here
        models={"local": "m"},
        priority=priority,
        max_concurrency=max_concurrency,
        admission=admission,
        first_token_timeout_s=0.5,
        connect_timeout_s=0.2,
    )


async def test_admission_limit():
    a = Admission(2, "spill")
    assert await a.try_acquire()
    assert await a.try_acquire()
    assert not await a.try_acquire()
    await a.release()
    assert await a.try_acquire()


async def test_admission_unlimited():
    a = Admission(0, "spill")
    for _ in range(10):
        assert await a.try_acquire()


async def test_admission_queue_waits():
    a = Admission(1, "queue")
    await a.try_acquire()

    async def release_soon():
        await asyncio.sleep(0.02)
        await a.release()

    task = asyncio.create_task(release_soon())
    waited = await a.acquire(1.0)
    await task
    assert waited is not None
    assert waited >= 0.01


async def test_admission_queue_timeout():
    a = Admission(1, "queue")
    await a.try_acquire()
    waited = await a.acquire(0.02)
    assert waited is None


def test_candidates_sorted_by_health_then_priority():
    settings = make_settings(
        backends=[backend("b", 10, 0), backend("a", 0, 0, kind="openai")]
    )
    r = Router(settings, GatewayMetrics(True))
    cands = r.candidates("local")
    assert [c.cfg.name for c in cands] == ["a", "b"]


async def test_open_fails_when_nothing_listens():
    settings = make_settings(
        backends=[backend("dead", 0, 0)],
    )
    r = Router(settings, GatewayMetrics(True))
    from gateway.schemas import ChatCompletionRequest

    req = ChatCompletionRequest(
        model="local",
        messages=[{"role": "user", "content": "hi"}],
        stream=True,
    )
    with pytest.raises((NoBackendAvailable, UpstreamError, Exception)):
        await r.open(req, "local")


# --- failover and first-token contract with scripted adapters --------------

from gateway.upstream.base import UpstreamEvent


class FakeAdapter:
    def __init__(self, script, healthy=True, delay_s=0.0):
        self.script = script  # list of UpstreamEvent | Exception
        self.healthy = healthy
        self.delay_s = delay_s
        self.calls = 0
        self.closed = False

    async def stream_chat(self, req, upstream_model):
        self.calls += 1
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        for item in self.script:
            if isinstance(item, Exception):
                raise item
            yield item

    async def health(self):
        return self.healthy

    async def close(self):
        self.closed = True


def _req():
    from gateway.schemas import ChatCompletionRequest

    return ChatCompletionRequest(
        model="local", messages=[{"role": "user", "content": "hi"}], stream=True
    )


def _router(*cfgs):
    r = Router(make_settings(backends=list(cfgs)), GatewayMetrics(True))
    return r, {rt.cfg.name: rt for rt in r.runtimes}


OK = [UpstreamEvent(content="hi"), UpstreamEvent(finish_reason="stop")]


async def test_failover_before_first_token():
    r, rts = _router(backend("primary", 0, 0), backend("secondary", 1, 0))
    rts["primary"].adapter = FakeAdapter([UpstreamError("boom", kind="upstream_5xx")])
    rts["secondary"].adapter = FakeAdapter(OK)
    handle = await r.open(_req(), "local")
    assert handle.backend == "secondary"
    assert handle.fallback_from == ["primary:upstream_5xx"]
    contents = [e.content async for e in handle.events()]
    assert contents[0] == "hi"
    await handle.success()
    await handle.aclose()
    assert rts["secondary"].admission.active == 0
    assert rts["primary"].admission.active == 0


async def test_ttft_timeout_and_empty_stream_fail_over():
    slow = backend("slow", 0, 0)
    slow.first_token_timeout_s = 0.05
    r, rts = _router(slow, backend("empty", 1, 0), backend("good", 2, 0))
    rts["slow"].adapter = FakeAdapter(OK, delay_s=0.5)
    # Only non-meaningful events, then the stream ends.
    rts["empty"].adapter = FakeAdapter([UpstreamEvent(raw={"keepalive": True})])
    rts["good"].adapter = FakeAdapter(OK)
    handle = await r.open(_req(), "local")
    assert handle.backend == "good"
    assert handle.fallback_from == ["slow:ttft_timeout", "empty:empty_stream"]
    await handle.aclose()


async def test_all_backends_fail_raises_no_backend():
    r, rts = _router(backend("a", 0, 0), backend("b", 1, 0))
    rts["a"].adapter = FakeAdapter([UpstreamError("x", kind="connect")])
    rts["b"].adapter = FakeAdapter([RuntimeError("bug")])
    with pytest.raises(NoBackendAvailable) as info:
        await r.open(_req(), "local")
    assert "a:connect" in str(info.value.message)
    assert "b:internal" in str(info.value.message)


async def test_open_circuit_is_skipped():
    r, rts = _router(backend("a", 0, 0), backend("b", 1, 0))
    for _ in range(10):
        rts["a"].breaker.on_failure(rts["a"].breaker.acquire())
    rts["a"].adapter = FakeAdapter(OK)
    rts["b"].adapter = FakeAdapter(OK)
    handle = await r.open(_req(), "local")
    assert handle.backend == "b"
    assert rts["a"].adapter.calls == 0
    await handle.aclose()


async def test_saturated_backends_queue_in_phase_two():
    r, rts = _router(backend("only", 0, 1, admission="queue"))
    rts["only"].adapter = FakeAdapter(OK)
    first = await r.open(_req(), "local")

    async def finish_first():
        await asyncio.sleep(0.03)
        await first.success()
        await first.aclose()

    task = asyncio.create_task(finish_first())
    second = await r.open(_req(), "local")
    await task
    assert second.queue_wait_s > 0
    await second.aclose()


async def test_client_disconnect_releases_slot_without_tripping_breaker():
    r, rts = _router(backend("a", 0, 1))
    rts["a"].adapter = FakeAdapter(OK)
    handle = await r.open(_req(), "local")
    await handle.aclose()  # consumer went away before success/failure
    assert rts["a"].admission.active == 0
    assert rts["a"].breaker.snapshot()["state"] == "closed"


async def test_health_check_marks_and_sorts_unhealthy_last():
    r, rts = _router(backend("a", 0, 0), backend("b", 1, 0))
    rts["a"].adapter = FakeAdapter(OK, healthy=False)
    rts["b"].adapter = FakeAdapter(OK, healthy=True)
    await r.check_health_once()
    assert [c.cfg.name for c in r.candidates("local")] == ["b", "a"]
    snap = r.snapshot()
    assert snap["a"]["healthy"] is False
    await r.close()
    assert rts["a"].adapter.closed
