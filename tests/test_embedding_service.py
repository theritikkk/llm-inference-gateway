"""The standalone embedding service (services/embedding/main.py).

The model is replaced by a fake so these run without FastEmbed; batching,
backpressure, auth and error mapping are the service's own code.
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import httpx
import numpy as np
import pytest

SERVICE = Path(__file__).resolve().parents[1] / "services" / "embedding" / "main.py"


class FakeFastEmbed:
    def __init__(self, model_name: str) -> None:
        self.dim = 4
        self.id = "fastembed:fake:4:v1"
        self.calls: list[list[str]] = []
        self.fail = False
        self.delay_s = 0.0

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        self.calls.append(list(texts))
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.fail:
            raise ValueError("model exploded")
        out = []
        for t in texts:
            v = np.zeros(4, dtype=np.float32)
            v[len(t) % 4] = 1.0
            out.append(v)
        return out


@pytest.fixture
def mod(monkeypatch):
    spec = importlib.util.spec_from_file_location("embedding_service_under_test", SERVICE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "FastEmbed", FakeFastEmbed)
    monkeypatch.setattr(module, "WINDOW_MS", 20.0)
    return module


@pytest.fixture
async def client(mod):
    async with mod.app.router.lifespan_context(mod.app):
        transport = httpx.ASGITransport(app=mod.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://svc") as c:
            yield c


async def test_roundtrip_readyz_and_metrics(mod, client):
    r = await client.post("/embed", json={"texts": ["abc", "de"]})
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "fastembed:fake:4:v1"
    assert body["dim"] == 4
    assert body["vectors"] == [[0.0, 0.0, 0.0, 1.0], [0.0, 0.0, 1.0, 0.0]]
    assert body["meta"]["batch"] == 2

    ready = (await client.get("/readyz")).json()
    assert ready == {"status": "ready", "dim": 4, "id": "fastembed:fake:4:v1"}

    metrics = (await client.get("/metrics")).text
    assert 'embedding_requests_total{outcome="ok"} 1.0' in metrics
    assert "embedding_model_info 1.0" in metrics


async def test_concurrent_requests_share_one_inference(mod, client):
    rs = await asyncio.gather(*(client.post("/embed", json={"texts": [f"t{i}"]}) for i in range(4)))
    assert [r.status_code for r in rs] == [200] * 4
    calls = mod.engine.provider.calls
    assert len(calls) == 1
    assert sorted(calls[0]) == ["t0", "t1", "t2", "t3"]


async def test_bearer_token_is_required_when_set(mod, client, monkeypatch):
    monkeypatch.setattr(mod, "TOKEN", "s3cret")
    assert (await client.post("/embed", json={"texts": ["x"]})).status_code == 401
    wrong = {"authorization": "Bearer nope"}
    assert (await client.post("/embed", json={"texts": ["x"]}, headers=wrong)).status_code == 401
    right = {"authorization": "Bearer s3cret"}
    assert (await client.post("/embed", json={"texts": ["x"]}, headers=right)).status_code == 200


async def test_queue_full_is_429_with_retry_after(mod, client, monkeypatch):
    monkeypatch.setattr(mod, "QUEUE_MAX", 2)
    r = await client.post("/embed", json={"texts": ["a", "b", "c"]})
    assert r.status_code == 429
    assert r.headers["retry-after"] == "1"
    assert mod.engine.provider.calls == []


async def test_model_failure_is_502_not_429_and_service_recovers(mod, client):
    mod.engine.provider.fail = True
    r = await client.post("/embed", json={"texts": ["x"]})
    assert r.status_code == 502
    assert "model exploded" in r.json()["error"]
    mod.engine.provider.fail = False
    assert (await client.post("/embed", json={"texts": ["x"]})).status_code == 200


@pytest.mark.parametrize("n", [0, 65])
async def test_text_count_is_validated(mod, client, n):
    r = await client.post("/embed", json={"texts": ["x"] * n})
    assert r.status_code == 422


async def test_cancelled_caller_is_never_embedded(mod, client):
    engine = mod.engine
    engine.provider.delay_s = 0.2
    busy = asyncio.create_task(engine.embed(["busy"]))
    await asyncio.sleep(0.08)  # the worker is now inside the slow inference
    dead = asyncio.create_task(engine.embed(["dead"]))
    await asyncio.sleep(0.01)
    dead.cancel()
    with pytest.raises(asyncio.CancelledError):
        await dead
    await busy
    engine.provider.delay_s = 0.0
    await engine.embed(["after"])
    flat = [t for call in engine.provider.calls for t in call]
    assert "dead" not in flat
    assert flat == ["busy", "after"]
    metrics = (await client.get("/metrics")).text
    assert "embedding_dropped_total 1.0" in metrics
