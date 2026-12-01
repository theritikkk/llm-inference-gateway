"""RemoteEmbedder against a scripted HTTP service. No real FastEmbed needed."""

import numpy as np
import pytest
from httpx import ASGITransport, AsyncClient, MockTransport

from gateway.cache.embedding import RemoteEmbedder


def _service_app():
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse

    app = FastAPI()

    @app.post("/embed")
    async def embed(request: Request):
        body = await request.json()
        texts = body.get("texts") or []
        if not texts:
            return JSONResponse({"error": "empty"}, status_code=400)
        # Deterministic 4-dim vectors so cosine is checkable.
        vecs = []
        for t in texts:
            v = np.zeros(4, dtype=np.float32)
            v[min(3, len(t) % 4)] = 1.0
            vecs.append([float(x) for x in v])
        return {
            "id": "fastembed:test:4:v1",
            "dim": 4,
            "vectors": vecs,
            "meta": {"queued_ms": 0.1, "infer_ms": 0.2, "batch": len(texts)},
        }

    @app.get("/readyz")
    async def readyz():
        return {"status": "ready", "dim": 4, "id": "fastembed:test:4:v1"}

    return app


async def test_remote_embedder_roundtrip():
    transport = ASGITransport(app=_service_app())
    # RemoteEmbedder uses httpx.AsyncClient; point it at a mock transport.
    provider = RemoteEmbedder("http://embed.test", model="test", timeout_s=2, dim=4)
    # Swap the client's transport.
    provider._client = AsyncClient(transport=transport, base_url="http://embed.test")
    try:
        vecs = await provider.embed_batch(["hello", "world"])
        assert len(vecs) == 2
        assert vecs[0].shape == (4,)
        assert provider.dim == 4
        assert "fastembed:test:4:v1" in provider.id
    finally:
        await provider._client.aclose()


async def test_remote_embedder_overload_raises():
    def handler(request):
        import httpx as _h

        return _h.Response(429, json={"error": "queue full"})

    provider = RemoteEmbedder("http://embed.test", model="test", timeout_s=1, dim=4)
    provider._client = AsyncClient(transport=MockTransport(handler), base_url="http://embed.test")
    try:
        with pytest.raises(RuntimeError, match="overloaded"):
            await provider.embed_batch(["x"])
    finally:
        await provider._client.aclose()


def test_settings_remote_provider():
    from gateway.config import BackendConfig, Settings, TenantConfig

    s = Settings(
        backends=[
            BackendConfig(
                name="x",
                kind="ollama",
                base_url="http://x",
                models={"*": "m"},
            )
        ],
        tenants={"k": TenantConfig(api_key="k", tenant="t")},
        embedding_provider="remote",
        embedding_url="http://embed:8100",
    )
    assert s.embedding_provider == "remote"
    assert s.embedding_url == "http://embed:8100"
    s.validate()
