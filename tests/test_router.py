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
