import asyncio

import pytest

from gateway.cache import MemoryStore, SemanticCache
from gateway.metrics import GatewayMetrics
from gateway.stats import Stats
from tests.conftest import (
    ScriptedBackend,
    chat_req,
    collect_sse,
    make_pipeline,
    make_settings,
    make_tenant,
    unit,
)


class SlowEmbedder:
    """Deliberately exceeds the lookup budget."""

    id = "slow:test:8:v1"
    dim = 8

    def __init__(self, delay_s: float = 0.3) -> None:
        self.delay_s = delay_s

    async def embed_batch(self, texts):
        await asyncio.sleep(self.delay_s)
        return [unit(0.0) for _ in texts]

    async def close(self):
        return None


async def test_lookup_budget_skips_slow_embedder():
    settings = make_settings()
    settings.cache_lookup_budget_ms = 20.0
    store = MemoryStore(100, 3600)
    from gateway.cache import EmbeddingBatcher

    batcher = EmbeddingBatcher(SlowEmbedder(0.3), 0.5, 8)
    cache = SemanticCache(settings, store, batcher, GatewayMetrics(True), Stats())
    backend = ScriptedBackend(["hello from upstream"])
    from gateway.cache import MemoryFlight
    from gateway.pipeline import Pipeline
    from gateway.ratelimit import RateLimiter

    pipeline = Pipeline(
        settings,
        cache,
        backend,
        RateLimiter(settings, GatewayMetrics(True), None),
        MemoryFlight(True),
        GatewayMetrics(True),
        Stats(),
    )
    opened = await pipeline.open(chat_req("what is a token bucket"), make_tenant(), "r1")
    assert opened.cache_result.result == "miss"
    assert opened.cache_result.reason == "lookup_budget"
    assert opened.handle is not None  # went upstream instead of waiting
    out = await collect_sse(pipeline, opened)
    assert out["done"]
    await batcher.close()


async def test_lookup_budget_allows_fast_embedder():
    settings = make_settings()
    settings.cache_lookup_budget_ms = 500.0
    vecs = {"what is a token bucket": unit(0.0)}
    backend = ScriptedBackend(["x"])
    pipeline, _, _ = make_pipeline(settings, vecs, backend)
    opened = await pipeline.open(chat_req("what is a token bucket"), make_tenant(), "r1")
    assert opened.cache_result.result == "miss"
    await collect_sse(pipeline, opened)


async def test_hosted_cap_rejects_when_only_hosted_exists():
    from gateway.config import BackendConfig
    from gateway.ratelimit import HostedBudget

    settings = make_settings(
        backends=[
            BackendConfig(
                name="paid",
                kind="openai",
                base_url="http://127.0.0.1:9",
                api_key="k",
                models={"local": "m"},
                hosted=True,
            )
        ]
    )
    tenant = make_tenant(hosted_calls_per_min=1)
    backend = ScriptedBackend(["ok"])
    backend.hosted = True
    pipeline, _, _ = make_pipeline(settings, {}, backend)
    pipeline.hosted = HostedBudget()
    opened = await pipeline.open(chat_req("first"), tenant, "r1", bypass_cache=True)
    assert opened.handle is not None
    await collect_sse(pipeline, opened)
    with pytest.raises(Exception) as exc:
        await pipeline.open(chat_req("second different prompt"), tenant, "r2", bypass_cache=True)
    assert "hosted spend cap" in str(exc.value).lower()
    assert backend.calls == 1


async def test_hosted_cap_still_serves_local_backend():
    """Over the cap, a tenant keeps the free backend instead of a 429."""
    from gateway.ratelimit import HostedBudget

    settings = make_settings()
    tenant = make_tenant(hosted_calls_per_min=1)
    backend = ScriptedBackend(["local ok"])
    backend.hosted = False
    pipeline, _, _ = make_pipeline(settings, {}, backend)
    pipeline.hosted = HostedBudget()
    await pipeline.hosted.reserve("acme", 1)  # cap already consumed elsewhere
    opened = await pipeline.open(chat_req("local please"), tenant, "r1", bypass_cache=True)
    assert opened.handle is not None
    out = await collect_sse(pipeline, opened)
    assert out["done"]
    # No paid slot was consumed for a free backend.
    assert await pipeline.hosted.used("acme") == 1


async def test_hosted_cap_is_atomic_under_concurrency():
    """50 concurrent opens against a cap of 10 must admit at most 10."""
    import asyncio

    from gateway.ratelimit import HostedBudget

    settings = make_settings()
    tenant = make_tenant(hosted_calls_per_min=10)
    backend = ScriptedBackend(["ok"])
    backend.hosted = True
    pipeline, _, _ = make_pipeline(settings, {}, backend)
    pipeline.hosted = HostedBudget()

    async def one(i: int):
        try:
            await pipeline.open(chat_req(f"prompt number {i}"), tenant, f"r{i}", bypass_cache=True)
            return 1
        except Exception:
            return 0

    admitted = sum(await asyncio.gather(*(one(i) for i in range(50))))
    assert admitted == 10, f"admitted {admitted}, expected 10"
    assert backend.calls == 10


async def test_alias_ttl_and_delete():
    vecs = {"canonical": unit(0.0), "paraphrase": unit(0.15)}
    cache_settings = make_settings(cache_alias_ttl_s=60)
    store = MemoryStore(100, 3600)
    from gateway.cache import EmbeddingBatcher
    from tests.conftest import ScriptedEmbedder

    batcher = EmbeddingBatcher(ScriptedEmbedder(vecs), 0.5, 8)
    cache = SemanticCache(cache_settings, store, batcher, GatewayMetrics(True), Stats())
    src = await cache.store(
        "ns",
        "canonical",
        "answer",
        finish_reason="stop",
        prompt_tokens=1,
        completion_tokens=1,
        backend="b",
        model="m",
    )
    assert src
    entry = (await cache.lookup("ns", "canonical")).entry
    assert await cache.store_alias("ns", "paraphrase", entry, similarity=0.9)
    assert (await cache.lookup("ns", "paraphrase")).reason == "alias"
    assert await cache.delete_alias("ns", "paraphrase")
    # The alias is gone; a semantic lookup may still legitimately match the
    # primary, but it must not be served as a cached alias any more.
    after = await cache.lookup("ns", "paraphrase")
    assert after.reason != "alias"
    # The primary is untouched by an alias delete.
    assert (await cache.lookup("ns", "canonical")).reason == "exact"


async def test_dashboard_requires_login(app_client):
    app, client = app_client
    r = await client.get("/dashboard")
    assert r.status_code == 200
    assert "Admin sign in" in r.text
    assert "Serving overview" not in r.text

    bad = await client.post("/admin/login", json={"token": "nope"})
    assert bad.status_code == 403

    ok = await client.post("/admin/login", json={"token": "test-admin"})
    assert ok.status_code == 200
    r2 = await client.get("/dashboard")
    assert "Serving overview" in r2.text


async def test_admin_stats_accepts_cookie(app_client):
    app, client = app_client
    await client.post("/admin/login", json={"token": "test-admin"})
    r = await client.get("/admin/stats")
    assert r.status_code == 200


class ThreadSlowEmbedder:
    """Models a real ONNX call: work continues in a thread after cancellation."""

    id = "threadslow:test:8:v1"
    dim = 8

    def __init__(self, delay_s: float = 0.35) -> None:
        self.delay_s = delay_s
        self.calls = 0

    async def embed_batch(self, texts):
        import asyncio as _a
        import time as _t

        self.calls += 1

        def work():
            _t.sleep(self.delay_s)  # a real thread keeps running
            return [unit(0.0) for _ in texts]

        return await _a.to_thread(work)

    async def close(self):
        return None


async def test_cancelled_lookup_then_embed_finishes_does_not_crash():
    """A timeout must not poison the next request when the embed completes."""
    import asyncio

    from gateway.cache import EmbeddingBatcher, MemoryFlight
    from gateway.pipeline import Pipeline
    from gateway.ratelimit import RateLimiter

    settings = make_settings()
    settings.cache_lookup_budget_ms = 20.0
    store = MemoryStore(100, 3600)
    embedder = ThreadSlowEmbedder(0.35)
    batcher = EmbeddingBatcher(embedder, 0.5, 8)
    cache = SemanticCache(settings, store, batcher, GatewayMetrics(True), Stats())
    backend = ScriptedBackend(["from upstream"])
    pipeline = Pipeline(
        settings,
        cache,
        backend,
        RateLimiter(settings, GatewayMetrics(True), None),
        MemoryFlight(True),
        GatewayMetrics(True),
        Stats(),
    )
    tenant = make_tenant()

    first = await pipeline.open(chat_req("first slow prompt"), tenant, "r1")
    assert first.cache_result.reason == "lookup_budget"
    await collect_sse(pipeline, first)

    # Let the abandoned thread finish and try to resolve its future.
    await asyncio.sleep(0.6)

    second = await pipeline.open(chat_req("second prompt"), tenant, "r2")
    out = await collect_sse(pipeline, second)
    assert out["done"]
    await batcher.close()


async def test_skipped_lookup_is_stored_in_background_then_hits():
    """A budget-skipped miss must still warm the cache."""
    import asyncio

    from gateway.cache import CacheWriter, EmbeddingBatcher, MemoryFlight
    from gateway.pipeline import Pipeline
    from gateway.ratelimit import RateLimiter

    settings = make_settings()
    settings.cache_lookup_budget_ms = 20.0
    store = MemoryStore(100, 3600)
    embedder = ThreadSlowEmbedder(0.2)
    batcher = EmbeddingBatcher(embedder, 0.5, 8)
    cache = SemanticCache(settings, store, batcher, GatewayMetrics(True), Stats())
    writer = CacheWriter(cache, workers=1, maxsize=8)
    await writer.start()
    backend = ScriptedBackend(["cached answer"])
    pipeline = Pipeline(
        settings,
        cache,
        backend,
        RateLimiter(settings, GatewayMetrics(True), None),
        MemoryFlight(True),
        GatewayMetrics(True),
        Stats(),
        writer=writer,
    )
    tenant = make_tenant()

    first = await pipeline.open(chat_req("warm me please"), tenant, "r1")
    assert first.cache_result.reason == "lookup_budget"
    await collect_sse(pipeline, first)

    # Background writer embeds and stores.
    for _ in range(40):
        await asyncio.sleep(0.05)
        if await store.count("ns") or writer.qsize() == 0:
            break
    await asyncio.sleep(0.5)

    second = await pipeline.open(chat_req("warm me please"), tenant, "r2")
    assert second.cache_result.result == "hit"
    assert second.cache_result.reason == "exact"
    assert backend.calls == 1
    await writer.close()
    await batcher.close()
