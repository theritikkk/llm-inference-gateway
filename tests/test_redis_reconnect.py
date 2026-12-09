"""Redis down at startup: the gateway must attach once Redis comes back."""

import asyncio
import shutil
import socket

import pytest
from httpx import ASGITransport, AsyncClient

from gateway.cache import RedisFlight, RedisStore
from gateway.main import create_app
from gateway.ratelimit import RedisLimiter
from tests.conftest import ScriptedEmbedder, make_settings

pytestmark = pytest.mark.skipif(
    shutil.which("redis-server") is None, reason="redis-server binary not installed"
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_gateway_attaches_redis_after_startup_outage(tmp_path):
    port = _free_port()
    settings = make_settings(
        redis_url=f"redis://127.0.0.1:{port}/0",
        redis_reconnect_initial_s=0.1,
        redis_reconnect_max_s=0.2,
        redis_required_for_ready=True,
    )
    app = create_app(settings, embedder_override=ScriptedEmbedder({}), start_health_loop=False)
    proc = None
    try:
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
                r = await client.get("/readyz")
                assert r.status_code == 503
                assert r.json()["cache"] == "memory"

                proc = await asyncio.create_subprocess_exec(
                    "redis-server",
                    "--port",
                    str(port),
                    "--save",
                    "",
                    "--dir",
                    str(tmp_path),
                    stdout=asyncio.subprocess.DEVNULL,
                )
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    if app.state.redis_ok:
                        break
                assert app.state.redis_ok
                assert isinstance(app.state.store, RedisStore)
                assert app.state.cache.backend is app.state.store
                assert isinstance(app.state.pipeline.flight, RedisFlight)
                assert isinstance(app.state.limiter.backend, RedisLimiter)
                r = await client.get("/readyz")
                assert r.status_code == 200
                assert r.json()["cache"] == "redis"
                assert r.json()["redis"] is True
    finally:
        if proc is not None:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=5)
