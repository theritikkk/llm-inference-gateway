"""Embedding providers, the micro-batcher, and the provider fallback chain.

HTTP providers run against httpx MockTransport. The real FastEmbed test runs
only when the `embeddings` extra is installed and the model can load.
"""

from __future__ import annotations

import asyncio

import httpx
import numpy as np
import pytest

from gateway.cache import embedding as emb
from gateway.cache.embedding import (
    EmbeddingBatcher,
    HashingEmbedder,
    OllamaEmbedProvider,
    OpenAIEmbedProvider,
    build_embedding_provider,
)
from tests.conftest import make_settings


def _mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# --- HTTP providers -------------------------------------------------------


async def test_ollama_provider_probes_dim_and_normalizes():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        seen.append((request.url.path, body))
        return httpx.Response(200, json={"embeddings": [[3.0, 4.0, 0.0] for _ in body["input"]]})

    p = OllamaEmbedProvider("http://ollama:11434/", "nomic-embed-text")
    await p._client.aclose()
    p._client = _mock_client(handler)
    await p._probe()
    assert p.dim == 3
    assert p.id == "ollama:nomic-embed-text:3:v1"
    vecs = await p.embed_batch(["a", "b"])
    assert len(vecs) == 2
    np.testing.assert_allclose(vecs[0], [0.6, 0.8, 0.0], rtol=1e-6)
    assert seen[-1] == ("/api/embed", {"model": "nomic-embed-text", "input": ["a", "b"]})
    await p.close()


async def test_ollama_provider_raises_on_http_error():
    p = OllamaEmbedProvider("http://ollama:11434", "m")
    await p._client.aclose()
    p._client = _mock_client(lambda r: httpx.Response(500, text="boom"))
    with pytest.raises(httpx.HTTPStatusError):
        await p.embed_batch(["x"])
    await p.close()


async def test_openai_provider_orders_by_index_and_sets_dim():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        assert request.headers["authorization"] == "Bearer k"
        # Out of order on purpose.
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 2.0]},
                    {"index": 0, "embedding": [5.0, 0.0]},
                ]
            },
        )

    p = OpenAIEmbedProvider("https://api.example/", "k", "text-embedding-3-small")
    await p._client.aclose()
    p._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), headers={"authorization": "Bearer k"}
    )
    vecs = await p.embed_batch(["first", "second"])
    np.testing.assert_allclose(vecs[0], [1.0, 0.0])
    np.testing.assert_allclose(vecs[1], [0.0, 1.0])
    assert p.dim == 2
    assert p.id == "openai:text-embedding-3-small:2:v1"
    await p.close()


# --- Batcher --------------------------------------------------------------


class CountingProvider:
    def __init__(self, dim: int = 4, fail: Exception | None = None, short: bool = False):
        self.dim = dim
        self.id = "counting:4:v1"
        self.calls: list[list[str]] = []
        self.fail = fail
        self.short = short
        self.closed = False

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        self.calls.append(list(texts))
        await asyncio.sleep(0)
        if self.fail:
            raise self.fail
        out = [np.full(self.dim, float(len(t)), dtype=np.float32) for t in texts]
        return out[:-1] if self.short else out

    async def close(self) -> None:
        self.closed = True


async def test_batcher_coalesces_concurrent_calls_into_one_batch():
    provider = CountingProvider()
    batches, waits = [], []
    b = EmbeddingBatcher(
        provider, window_ms=50, max_batch=8, on_batch=batches.append, on_wait=waits.append
    )
    vecs = await b.embed_many(["a", "bb", "ccc"])
    assert [float(v[0]) for v in vecs] == [1.0, 2.0, 3.0]
    assert provider.calls == [["a", "bb", "ccc"]]
    assert batches == [3]
    assert len(waits) == 3
    await b.close()
    assert provider.closed


async def test_batcher_respects_max_batch():
    provider = CountingProvider()
    b = EmbeddingBatcher(provider, window_ms=50, max_batch=2)
    await b.embed_many(["a", "b", "c", "d", "e"])
    assert [len(c) for c in provider.calls] == [2, 2, 1]
    await b.close()


async def test_batcher_propagates_provider_errors_and_keeps_running():
    provider = CountingProvider(fail=RuntimeError("model down"))
    b = EmbeddingBatcher(provider, window_ms=1, max_batch=4)
    with pytest.raises(RuntimeError, match="model down"):
        await b.embed("x")
    provider.fail = None
    vec = await b.embed("yy")
    assert float(vec[0]) == 2.0
    await b.close()


async def test_batcher_rejects_wrong_batch_size():
    b = EmbeddingBatcher(CountingProvider(short=True), window_ms=1, max_batch=4)
    with pytest.raises(RuntimeError, match="wrong batch size"):
        await b.embed("x")
    await b.close()


async def test_batcher_drops_abandoned_lookups():
    """A caller that gave up (cancelled future) costs no embedding work."""
    provider = CountingProvider()
    dropped: list[int] = []
    b = EmbeddingBatcher(provider, window_ms=30, max_batch=8, on_drop=dropped.append)
    loop = asyncio.get_running_loop()
    dead = loop.create_future()
    dead.cancel()
    await b._queue.put(("abandoned", dead))
    vec = await b.embed("live")
    assert float(vec[0]) == 4.0
    assert provider.calls == [["live"]]
    assert dropped == [1]
    await b.close()


async def test_batcher_refuses_after_close():
    b = EmbeddingBatcher(CountingProvider(), window_ms=1)
    await b.embed("x")
    await b.close()
    with pytest.raises(RuntimeError, match="closed"):
        await b.embed("y")


# --- Provider selection ---------------------------------------------------


async def test_hashing_embedder_is_deterministic_and_unit_norm():
    h = HashingEmbedder(64)
    a1, a2, b = await h.embed_batch(["Reverse a list", "Reverse a list", "boil water"])
    np.testing.assert_array_equal(a1, a2)
    for v in (a1, b):
        assert v.shape == (64,)
        assert abs(float(np.linalg.norm(v)) - 1.0) < 1e-5
    assert float(a1 @ b) < 0.99
    await h.close()


async def test_build_hashing_provider():
    p = await build_embedding_provider(make_settings(embedding_provider="hashing"))
    assert isinstance(p, HashingEmbedder)
    assert p.id == "hashing:384:v1"


async def test_auto_falls_back_to_ollama_then_hashing(monkeypatch):
    calls: list[str] = []

    async def no_fastembed(model):
        calls.append("fastembed")
        raise ImportError("fastembed not installed")

    async def no_ollama(base_url, model):
        calls.append(f"ollama:{model}")
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(emb, "_try_fastembed", no_fastembed)
    monkeypatch.setattr(emb, "_try_ollama", no_ollama)
    p = await build_embedding_provider(make_settings(embedding_provider="auto"))
    assert isinstance(p, HashingEmbedder)
    assert calls == ["fastembed", "ollama:nomic-embed-text"]


async def test_auto_uses_ollama_when_fastembed_missing(monkeypatch):
    sentinel = HashingEmbedder(8)
    sentinel.id = "ollama:nomic-embed-text:8:v1"

    async def no_fastembed(model):
        raise ImportError("fastembed not installed")

    async def ollama(base_url, model):
        return sentinel

    monkeypatch.setattr(emb, "_try_fastembed", no_fastembed)
    monkeypatch.setattr(emb, "_try_ollama", ollama)
    assert await build_embedding_provider(make_settings(embedding_provider="auto")) is sentinel


async def test_explicit_fastembed_does_not_silently_degrade(monkeypatch):
    async def no_fastembed(model):
        raise ImportError("fastembed not installed")

    monkeypatch.setattr(emb, "_try_fastembed", no_fastembed)
    with pytest.raises(ImportError):
        await build_embedding_provider(make_settings(embedding_provider="fastembed"))


async def test_remote_failure_raises_when_remote_is_required(monkeypatch):
    async def dead_remote(settings):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(emb, "_try_remote", dead_remote)
    with pytest.raises(httpx.ConnectError):
        await build_embedding_provider(
            make_settings(embedding_provider="remote", embedding_url="http://embed:8100")
        )


async def test_auto_with_url_falls_back_to_in_process(monkeypatch):
    sentinel = HashingEmbedder(8)

    async def dead_remote(settings):
        raise httpx.ConnectError("refused")

    async def fastembed(model):
        return sentinel

    monkeypatch.setattr(emb, "_try_remote", dead_remote)
    monkeypatch.setattr(emb, "_try_fastembed", fastembed)
    p = await build_embedding_provider(
        make_settings(embedding_provider="auto", embedding_url="http://embed:8100")
    )
    assert p is sentinel


# --- Real model -----------------------------------------------------------


def _fastembed_or_skip():
    pytest.importorskip("fastembed")
    try:
        return emb.FastEmbedProvider("BAAI/bge-small-en-v1.5")
    except Exception as exc:  # no network / no cached model
        pytest.skip(f"fastembed model unavailable: {exc}")


async def test_fastembed_paraphrase_scores_above_unrelated():
    p = _fastembed_or_skip()
    assert p.dim == 384
    assert p.id == "fastembed:BAAI/bge-small-en-v1.5:384:v1"
    a, b, c = await p.embed_batch(
        [
            "How do I reverse a list in Python?",
            "What's the way to reverse a Python list?",
            "What is the boiling point of water at sea level?",
        ]
    )
    for v in (a, b, c):
        assert abs(float(np.linalg.norm(v)) - 1.0) < 1e-5
    assert float(a @ b) > 0.84 > float(a @ c)


async def test_auto_with_url_falls_back_to_hashing_when_everything_is_down(monkeypatch):
    async def dead_remote(settings):
        raise httpx.ConnectError("refused")

    async def no_fastembed(model):
        raise ImportError("fastembed not installed")

    async def no_ollama(base_url, model):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(emb, "_try_remote", dead_remote)
    monkeypatch.setattr(emb, "_try_fastembed", no_fastembed)
    monkeypatch.setattr(emb, "_try_ollama", no_ollama)
    p = await build_embedding_provider(
        make_settings(embedding_provider="auto", embedding_url="http://embed:8100")
    )
    assert isinstance(p, HashingEmbedder)
