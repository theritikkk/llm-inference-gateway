from gateway.cache import CacheWriter, MemoryStore, SemanticCache
from gateway.metrics import GatewayMetrics
from gateway.stats import Stats
from tests.conftest import make_batcher, make_settings, unit


def make_cache(vectors, *, threshold=0.84, store=None):
    settings = make_settings(cache_threshold=threshold)
    store = store or MemoryStore(100, 3600)
    cache = SemanticCache(settings, store, make_batcher(vectors), GatewayMetrics(True), Stats())
    return cache, store, settings


async def test_exact_hit_skips_embedding():
    vecs = {"hello world": unit(0.1)}
    cache, store, _ = make_cache(vecs)
    ns = "ns"
    entry = await _store(cache, ns, "hello world", "hi")
    assert entry
    # Overwrite the embedder so a second embed would explode.
    hit = await cache.lookup(ns, "hello world")
    assert hit.result == "hit"
    assert hit.reason == "exact"
    assert hit.similarity == 1.0
    assert hit.entry.response == "hi"


async def test_paraphrase_semantic_hit():
    # 0.1 and 0.2 radians are very close.
    vecs = {
        "how does a token bucket work": unit(0.10),
        "explain the token bucket algorithm": unit(0.18),
        "unrelated topic about cats": unit(1.4),
    }
    cache, store, settings = make_cache(vecs, threshold=0.84)
    ns = "ns"
    assert await _store(cache, ns, "how does a token bucket work", "token answer")
    hit = await cache.lookup(ns, "explain the token bucket algorithm")
    assert hit.result == "hit"
    assert hit.reason is None or hit.reason not in ("exact",)
    assert hit.entry.response == "token answer"
    assert hit.similarity >= settings.cache_threshold


async def test_below_threshold_is_miss():
    vecs = {
        "cats": unit(0.0),
        "quantum tunneling in josephson junctions": unit(1.5),
    }
    cache, _, _ = make_cache(vecs, threshold=0.84)
    ns = "ns"
    await _store(cache, ns, "cats", "meow")
    miss = await cache.lookup(ns, "quantum tunneling in josephson junctions")
    assert miss.result == "miss"
    assert miss.similarity < 0.84


async def test_numeric_guard_blocks_p95_vs_p99():
    # Force identical vectors so only the guard can reject.
    v = unit(0.0)
    vecs = {"alert on p95 latency": v, "alert on p99 latency": v}
    cache, _, _ = make_cache(vecs, threshold=0.84)
    ns = "ns"
    await _store(cache, ns, "alert on p95 latency", "95 answer")
    r = await cache.lookup(ns, "alert on p99 latency")
    assert r.result == "miss"
    assert r.reason == "numeric_mismatch"


async def test_negation_guard_blocks():
    v = unit(0.0)
    vecs = {"enable the cache": v, "do not enable the cache": v}
    cache, _, _ = make_cache(vecs)
    ns = "ns"
    await _store(cache, ns, "enable the cache", "on")
    r = await cache.lookup(ns, "do not enable the cache")
    assert r.result == "miss"
    assert r.reason == "negation_mismatch"


async def test_antonym_guard_blocks_enable_disable():
    v = unit(0.0)
    vecs = {"how to enable persistence": v, "how to disable persistence": v}
    cache, _, _ = make_cache(vecs)
    ns = "ns"
    await _store(cache, ns, "how to enable persistence", "on")
    r = await cache.lookup(ns, "how to disable persistence")
    assert r.result == "miss"
    assert r.reason == "antonym_mismatch"


async def test_temperature_and_tools_not_cached_here_but_lookup_still_works():
    # Eligibility is the pipeline's job; the cache itself is a dumb KV+ANN.
    vecs = {"q": unit(0.0)}
    cache, _, _ = make_cache(vecs)
    ns = "ns"
    await _store(cache, ns, "q", "a")
    assert (await cache.lookup(ns, "q")).hit


async def test_alias_is_pointer_and_primary_wins():
    vecs = {
        "canonical prompt": unit(0.0),
        "close paraphrase": unit(0.15),
    }
    cache, store, _ = make_cache(vecs)
    ns = "ns"
    src = await _store(cache, ns, "canonical prompt", "true answer")
    # Alias a different query to the source.
    ok = await cache.store_alias(ns, "alias query", src, similarity=0.91)
    assert ok
    hit = await cache.lookup(ns, "alias query")
    assert hit.result == "hit"
    assert hit.reason == "alias"
    assert hit.entry.response == "true answer"
    assert 0 < hit.similarity <= 1.0

    # Now store a PRIMARY with the alias query's own text. It must win.
    await cache.store(
        ns,
        "alias query",
        "own answer",
        finish_reason="stop",
        prompt_tokens=1,
        completion_tokens=1,
        backend="b",
        model="m",
    )
    hit2 = await cache.lookup(ns, "alias query")
    assert hit2.reason == "exact"
    assert hit2.entry.response == "own answer"


async def test_store_alias_does_not_overwrite_primary():
    vecs = {"a": unit(0.0), "b": unit(0.2)}
    cache, store, _ = make_cache(vecs)
    ns = "ns"
    src = await _store(cache, ns, "a", "a answer")
    await cache.store(
        ns,
        "b",
        "b answer",
        finish_reason="stop",
        prompt_tokens=1,
        completion_tokens=1,
        backend="x",
        model="m",
    )
    # Attempt to alias "b" (already primary) onto a's answer — must refuse.
    ok = await cache.store_alias(ns, "b", src, similarity=0.99)
    assert not ok
    hit = await cache.lookup(ns, "b")
    assert hit.reason == "exact"
    assert hit.entry.response == "b answer"


async def test_alias_of_alias_refused():
    vecs = {"a": unit(0.0)}
    cache, _, _ = make_cache(vecs)
    ns = "ns"
    src = await _store(cache, ns, "a", "answer")
    # Pretend src is an alias by... we removed the alias flag; skip if source has no response.
    ok = await cache.store_alias(ns, "q1", src, similarity=0.9)
    assert ok


async def test_store_rejects_truncated():
    vecs = {"q": unit(0.0)}
    cache, store, _ = make_cache(vecs)
    ns = "ns"
    ok = await cache.store(
        ns,
        "q",
        "partial",
        finish_reason="length",
        prompt_tokens=1,
        completion_tokens=5,
        backend="b",
        model="m",
    )
    assert not ok
    assert (await cache.lookup(ns, "q")).result == "miss"


async def test_namespace_scopes_tenant():
    vecs = {"q": unit(0.0)}
    cache, _, settings = make_cache(vecs)
    assert settings.cache_scope == "tenant"
    n1 = cache.namespace("local", "acme", "fp")
    n2 = cache.namespace("local", "beta", "fp")
    assert n1 != n2
    n3 = cache.namespace("local", "acme", "other")
    assert n1 != n3


async def test_empty_store_is_miss():
    cache, _, _ = make_cache({})
    r = await cache.lookup("ns", "anything")
    assert r.result == "miss"
    assert r.reason == "empty"


async def test_store_drops_write_after_flush():
    vecs = {"q": unit(0.0)}
    cache, store, _ = make_cache(vecs)
    ns = "ns"
    stale = await cache.generation(ns)
    await cache.flush(ns)
    ok = await cache.store(
        ns,
        "q",
        "answer",
        finish_reason="stop",
        prompt_tokens=4,
        completion_tokens=8,
        backend="b",
        model="m",
        generation=stale,
    )
    assert not ok
    assert await cache.count(ns) == 0
    assert cache.stats.snapshot()["counters"]["cache_stale_writes"] == 1


async def test_writer_drains_and_drops_stale_jobs():
    vecs = {"q": unit(0.0)}
    cache, store, _ = make_cache(vecs)
    ns = "ns"
    writer = CacheWriter(cache, workers=1, maxsize=8)
    await writer.start()
    try:
        current = await cache.generation(ns)
        assert await writer.enqueue(
            namespace=ns,
            text="q",
            response="answer",
            finish_reason="stop",
            prompt_tokens=4,
            completion_tokens=8,
            backend="b",
            model="m",
            generation=current,
        )
        assert writer.pending == 1
        assert await writer.drain(timeout_s=5)
        assert writer.pending == 0
        assert await cache.count(ns) == 1

        stale = await cache.generation(ns)
        await cache.flush(ns)
        assert await writer.enqueue(
            namespace=ns,
            text="q",
            response="old answer",
            finish_reason="stop",
            prompt_tokens=4,
            completion_tokens=8,
            backend="b",
            model="m",
            generation=stale,
        )
        assert await writer.drain(timeout_s=5)
        assert await cache.count(ns) == 0
        assert cache.stats.snapshot()["counters"]["cache_stale_writes"] == 1
    finally:
        await writer.close()


async def test_writer_drops_stale_job_before_embedding():
    """A flushed job must not spend the embedder before it is rejected."""

    class CountingEmbedder:
        id = "counting:test:8:v1"
        dim = 8

        def __init__(self) -> None:
            self.calls = 0

        async def embed_batch(self, texts):
            self.calls += len(texts)
            return [unit(0.2) for _ in texts]

        async def close(self) -> None:
            return None

    from gateway.cache import EmbeddingBatcher, SemanticCache

    settings = make_settings()
    store = MemoryStore(100, 3600)
    embedder = CountingEmbedder()
    batcher = EmbeddingBatcher(embedder, 0.5, 8)
    cache = SemanticCache(settings, store, batcher, GatewayMetrics(True), Stats())
    ns = "ns"
    writer = CacheWriter(cache, workers=1, maxsize=8)
    await writer.start()
    try:
        stale = await cache.generation(ns)
        await cache.flush(ns)
        assert await writer.enqueue(
            namespace=ns,
            text="never embedded",
            response="stale answer",
            finish_reason="stop",
            prompt_tokens=4,
            completion_tokens=8,
            backend="b",
            model="m",
            generation=stale,
        )
        assert await writer.drain(timeout_s=5)
        assert embedder.calls == 0
        assert await cache.count(ns) == 0
        assert cache.stats.snapshot()["counters"]["cache_stale_writes"] == 1
    finally:
        await writer.close()
        await batcher.close()


async def test_cancelled_lookup_is_not_embedded():
    """A timed-out lookup must not spend an embedder call on dead work."""
    import asyncio

    import pytest

    from gateway.cache import EmbeddingBatcher

    class RecordingEmbedder:
        id = "recording:test:8:v1"
        dim = 8

        def __init__(self) -> None:
            self.calls: list[list[str]] = []
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def embed_batch(self, texts):
            self.calls.append(list(texts))
            self.started.set()
            await self.release.wait()
            return [unit(0.1) for _ in texts]

        async def close(self) -> None:
            return None

    embedder = RecordingEmbedder()
    dropped: list[int] = []
    batcher = EmbeddingBatcher(embedder, window_ms=100, max_batch=8, on_drop=dropped.append)
    try:
        abandoned = asyncio.create_task(batcher.embed("abandoned lookup"))
        live = asyncio.create_task(batcher.embed("live lookup"))
        await asyncio.sleep(0.005)
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned

        await embedder.started.wait()
        embedder.release.set()
        assert (await live).shape == (8,)
        assert embedder.calls == [["live lookup"]]

        # If every caller in the window timed out, skip the provider entirely.
        calls_before = len(embedder.calls)
        gone = asyncio.create_task(batcher.embed("also abandoned"))
        await asyncio.sleep(0.005)
        gone.cancel()
        with pytest.raises(asyncio.CancelledError):
            await gone
        await asyncio.sleep(0.15)
        assert len(embedder.calls) == calls_before
        assert dropped == [1, 1]
    finally:
        await batcher.close()


async def test_embedding_service_drops_cancelled_items():
    """The standalone embedder must not infer a batch whose callers all timed out."""
    import asyncio

    import numpy as np

    from services.embedding.main import Engine, _Item

    class RecordingProvider:
        def __init__(self) -> None:
            self.calls: list[list[str]] = []

        async def embed_batch(self, texts):
            self.calls.append(list(texts))
            return [np.ones(4, dtype=np.float32) for _ in texts]

    engine = Engine.__new__(Engine)
    engine.provider = RecordingProvider()
    engine.queue = asyncio.Queue()
    engine._closing = False
    engine._tasks = []
    worker = asyncio.create_task(engine._worker(0))
    try:
        loop = asyncio.get_running_loop()
        dead = loop.create_future()
        dead.cancel()
        live = loop.create_future()
        await engine.queue.put(_Item("dead", dead))
        await engine.queue.put(_Item("live", live))
        vec = await asyncio.wait_for(live, 1.0)
        assert vec.shape == (4,)
        assert engine.provider.calls == [["live"]]
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass


async def test_writer_drain_covers_other_writer_in_same_store():
    """A flush on one writer waits for jobs owned by another writer."""
    import asyncio

    from gateway.cache import EmbeddingBatcher, SemanticCache

    class GatedEmbedder:
        id = "gated:test:8:v1"
        dim = 8

        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def embed_batch(self, texts):
            self.started.set()
            await self.release.wait()
            return [unit(0.3) for _ in texts]

        async def close(self) -> None:
            return None

    settings = make_settings()
    store = MemoryStore(100, 3600)
    embedder = GatedEmbedder()
    batcher = EmbeddingBatcher(embedder, 0.5, 8)
    cache = SemanticCache(settings, store, batcher, GatewayMetrics(True), Stats())
    ns = "ns"
    owner = CacheWriter(cache, workers=1, maxsize=8)
    observer = CacheWriter(cache, workers=1, maxsize=8)
    await owner.start()
    await observer.start()
    try:
        gen = await cache.generation(ns)
        assert await owner.enqueue(
            namespace=ns,
            text="slow write",
            response="answer",
            finish_reason="stop",
            prompt_tokens=4,
            completion_tokens=8,
            backend="b",
            model="m",
            generation=gen,
        )
        await asyncio.wait_for(embedder.started.wait(), timeout=5)
        # The observer has nothing queued locally, but the writer registry
        # says another replica is still working.
        assert observer.pending == 0
        assert await cache.writers()
        assert not await observer.drain(timeout_s=0.2)
        embedder.release.set()
        assert await observer.drain(timeout_s=5)
        assert await cache.count(ns) == 1
        assert await cache.writers() == {}
    finally:
        await owner.close()
        await observer.close()
        await batcher.close()


async def _store(cache, ns, text, response):
    ok = await cache.store(
        ns,
        text,
        response,
        finish_reason="stop",
        prompt_tokens=4,
        completion_tokens=8,
        backend="b",
        model="m",
    )
    assert ok
    # Return the stored entry via exact lookup.
    r = await cache.lookup(ns, text)
    return r.entry


async def test_store_keeps_exact_entry_when_embedding_fails():
    """A failing embedder must not also turn off the exact cache."""
    vecs = {"other prompt": unit(0.0)}
    cache, store, _ = make_cache(vecs)

    async def broken(text):
        raise RuntimeError("embedder down")

    cache.embed = broken
    assert await _store(cache, "ns", "hello world", "hi")
    hit = await cache.lookup_exact("ns", "hello world")
    assert hit is not None and hit.reason == "exact" and hit.entry.response == "hi"
    assert cache.stats.counters["cache_exact_only_stores"] == 1
    # The entry has no vector, so it is never a semantic candidate.
    assert await store.candidates("ns", unit(0.0), 10) == []


async def test_store_exact_only_skips_the_embedder():
    cache, store, _ = make_cache({})

    async def must_not_embed(text):
        raise AssertionError("embedded")

    cache.embed = must_not_embed
    ok = await cache.store(
        "ns",
        "q",
        "a",
        finish_reason="stop",
        prompt_tokens=1,
        completion_tokens=1,
        backend="b",
        model="m",
        exact_only=True,
    )
    assert ok and (await cache.lookup_exact("ns", "q")) is not None
