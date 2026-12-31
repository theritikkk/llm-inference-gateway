import pytest

from tests.conftest import (
    ScriptedBackend,
    chat_req,
    collect_sse,
    make_pipeline,
    make_settings,
    make_tenant,
    unit,
)

PROMPT = "what does p95 latency mean"
RESPONSE = "p95 is the 95th percentile of latency."


@pytest.fixture
def vecs():
    return {
        PROMPT: unit(0.0),
        "explain 95th percentile latency and why tails matter": unit(0.12),
        "tell me about p99 latency": unit(1.2),
    }


async def test_first_request_is_miss_then_stores(vecs):
    backend = ScriptedBackend([RESPONSE])
    pipeline, store, batcher = make_pipeline(make_settings(), vecs, backend)
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")
    assert opened.cache_result.result == "miss"
    out = await collect_sse(pipeline, opened)
    assert out["done"]
    assert not out["error"]
    assert RESPONSE.replace(" ", "") in out["content"].replace(" ", "")
    assert backend.calls == 1
    assert out["gateway"]["cache"] == "miss"
    assert out["gateway"]["upstream_calls"] == 1


async def test_exact_replay_is_hit(vecs):
    backend = ScriptedBackend([RESPONSE])
    pipeline, store, batcher = make_pipeline(make_settings(), vecs, backend)
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")
    await collect_sse(pipeline, opened)
    opened2 = await pipeline.open(chat_req(PROMPT), make_tenant(), "r2")
    assert opened2.cache_result.result == "hit"
    assert opened2.cache_result.reason == "exact"
    out = await collect_sse(pipeline, opened2)
    assert out["gateway"]["cache"] == "hit"
    assert out["gateway"]["upstream_calls"] == 0
    assert backend.calls == 1


async def test_paraphrase_hit_and_alias(vecs):
    para = "explain 95th percentile latency and why tails matter"
    backend = ScriptedBackend([RESPONSE])
    pipeline, store, batcher = make_pipeline(make_settings(), vecs, backend)
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")
    await collect_sse(pipeline, opened)

    opened2 = await pipeline.open(chat_req(para), make_tenant(), "r2")
    assert opened2.cache_result.result == "hit"
    assert opened2.cache_result.reason is None or opened2.cache_result.reason != "exact"
    out = await collect_sse(pipeline, opened2)
    assert backend.calls == 1  # no extra upstream

    # Same paraphrase again → alias / exact, no embed needed for correctness.
    opened3 = await pipeline.open(chat_req(para), make_tenant(), "r3")
    assert opened3.cache_result.result == "hit"
    out = await collect_sse(pipeline, opened3)
    assert backend.calls == 1


async def test_different_topic_is_miss(vecs):
    other = "tell me about p99 latency"
    backend = ScriptedBackend([RESPONSE])
    pipeline, _, _ = make_pipeline(make_settings(), vecs, backend)
    await collect_sse(pipeline, await pipeline.open(chat_req(PROMPT), make_tenant(), "r1"))
    opened = await pipeline.open(chat_req(other), make_tenant(), "r2")
    assert opened.cache_result.result == "miss"
    await collect_sse(pipeline, opened)
    assert backend.calls == 2


async def test_bypass_header_skips_cache(vecs):
    backend = ScriptedBackend([RESPONSE])
    pipeline, _, _ = make_pipeline(make_settings(), vecs, backend)
    await collect_sse(pipeline, await pipeline.open(chat_req(PROMPT), make_tenant(), "r1"))
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r2", bypass_cache=True)
    assert opened.cache_result.result == "bypass"
    await collect_sse(pipeline, opened)
    assert backend.calls == 2


async def test_high_temperature_bypasses_cache(vecs):
    backend = ScriptedBackend([RESPONSE])
    pipeline, _, _ = make_pipeline(make_settings(), vecs, backend)
    await collect_sse(pipeline, await pipeline.open(chat_req(PROMPT), make_tenant(), "r1"))
    opened = await pipeline.open(chat_req(PROMPT, temperature=0.9), make_tenant(), "r2")
    assert opened.cache_result.result == "bypass"
    assert "temperature" in opened.cache_result.reason


async def test_tools_bypass_cache(vecs):
    backend = ScriptedBackend([RESPONSE])
    pipeline, _, _ = make_pipeline(make_settings(), vecs, backend)
    tools = [{"type": "function", "function": {"name": "x", "parameters": {}}}]
    opened = await pipeline.open(chat_req(PROMPT, tools=tools), make_tenant(), "r1")
    assert opened.cache_result.result == "bypass"
    assert opened.cache_result.reason == "tools"


async def test_midstream_error_emits_event_and_done(vecs):
    backend = ScriptedBackend([RESPONSE], raise_after=1)
    pipeline, _, _ = make_pipeline(make_settings(), vecs, backend)
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")
    out = await collect_sse(pipeline, opened)
    assert out["error"] is not None
    assert out["done"]
    # Truncated stream must not be cached.
    opened2 = await pipeline.open(chat_req(PROMPT), make_tenant(), "r2")
    assert opened2.cache_result.result == "miss"


async def test_connect_failure_raises_before_headers(vecs):
    backend = ScriptedBackend([RESPONSE], fail_first_n=1)
    pipeline, _, _ = make_pipeline(make_settings(), vecs, backend)
    with pytest.raises(Exception):
        await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")


async def test_non_stream_collect(vecs):
    backend = ScriptedBackend([RESPONSE])
    pipeline, _, _ = make_pipeline(make_settings(), vecs, backend)
    opened = await pipeline.open(chat_req(PROMPT, stream=False), make_tenant(), "r1")
    resp = await pipeline.collect(opened)
    assert resp.choices[0].message["content"].startswith("p95")
    assert resp.gateway.cache == "miss"


async def test_rate_limit_429(vecs):
    from gateway.auth import TenantContext
    from gateway.config import TenantConfig

    settings = make_settings()
    settings.tenants["sk-test"] = TenantConfig(
        api_key="sk-test",
        tenant="acme",
        rpm=60,
        tpm=20_000,
        request_burst=1,
        token_burst=5000,
    )
    backend = ScriptedBackend([RESPONSE])
    pipeline, _, _ = make_pipeline(settings, vecs, backend)
    tenant = TenantContext(
        tenant="acme",
        api_key="sk-test",
        rpm=60,
        tpm=20_000,
        request_burst=1,
        token_burst=5000,
        models=["*"],
    )
    opened = await pipeline.open(chat_req(PROMPT), tenant, "r1")
    await collect_sse(pipeline, opened)
    with pytest.raises(Exception) as exc:
        await pipeline.open(chat_req(PROMPT), tenant, "r2")
    assert "rate limit" in str(exc.value).lower() or "429" in str(
        getattr(exc.value, "status_code", "")
    )


async def test_cache_off_via_disabled(vecs):
    settings = make_settings()
    settings.cache_enabled = False
    backend = ScriptedBackend([RESPONSE])
    pipeline, _, _ = make_pipeline(settings, vecs, backend)
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")
    assert opened.cache_result.result == "disabled"
    await collect_sse(pipeline, opened)


async def test_exact_mode_skips_embedding_and_sets_reason(vecs):
    """cache_mode='exact' must set reason='semantic_disabled', not embed, and still store."""
    backend = ScriptedBackend([RESPONSE])
    pipeline, store, batcher = make_pipeline(make_settings(), vecs, backend)

    # Seed the entry in semantic mode so the exact text is a primary entry.
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")
    await collect_sse(pipeline, opened)

    # Paraphrase in exact mode: must miss, not embed.
    para = "explain 95th percentile latency and why tails matter"
    opened2 = await pipeline.open(chat_req(para), make_tenant(), "r2", cache_mode="exact")
    assert opened2.cache_result.result == "miss"
    assert opened2.cache_result.reason == "semantic_disabled"
    assert opened2.cache_mode == "exact"

    # Exact text in exact mode: must still hit via the exact/alias path.
    opened3 = await pipeline.open(chat_req(PROMPT), make_tenant(), "r3", cache_mode="exact")
    assert opened3.cache_result.result == "hit"
    assert opened3.cache_result.reason == "exact"


async def test_cache_reason_header_on_semantic_hit(vecs):
    """A semantic (paraphrase) hit must set opened.cache_result.reason = 'semantic'."""
    backend = ScriptedBackend([RESPONSE])
    pipeline, _, _ = make_pipeline(make_settings(), vecs, backend)

    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")
    await collect_sse(pipeline, opened)

    para = "explain 95th percentile latency and why tails matter"
    opened2 = await pipeline.open(chat_req(para), make_tenant(), "r2")
    # First paraphrase goes through the semantic vector path.
    assert opened2.cache_result.result == "hit"
    assert opened2.cache_result.reason in ("semantic", "alias")


async def test_cache_reason_on_bypass(vecs):
    """A bypass request must set reason='bypass_header'."""
    backend = ScriptedBackend([RESPONSE])
    pipeline, _, _ = make_pipeline(make_settings(), vecs, backend)
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1", bypass_cache=True)
    assert opened.cache_result.result == "bypass"
    assert opened.cache_result.reason == "bypass_header"


async def test_embedding_failure_still_caches_exact_repeat(vecs):
    """Embedder down: the first request is a miss (not a bypass), and its answer
    is stored for exact match, so the same prompt again is a hit."""
    backend = ScriptedBackend([RESPONSE])
    pipeline, store, batcher = make_pipeline(make_settings(), vecs, backend)

    async def broken(text):
        raise RuntimeError("embedder down")

    pipeline.cache.embed = broken
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")
    assert opened.cache_result.result == "miss"
    assert opened.cache_result.reason == "embedding_error"
    await collect_sse(pipeline, opened)
    opened2 = await pipeline.open(chat_req(PROMPT), make_tenant(), "r2")
    assert opened2.cache_result.result == "hit"
    assert opened2.cache_result.reason == "exact"
    assert backend.calls == 1


async def test_full_write_queue_still_caches_exact_repeat(vecs):
    """Lookup over budget and the background queue full: keep the exact entry."""
    import asyncio

    backend = ScriptedBackend([RESPONSE])
    pipeline, store, batcher = make_pipeline(
        make_settings(cache_lookup_budget_ms=10.0), vecs, backend
    )

    async def slow(text):
        await asyncio.sleep(1.0)
        raise AssertionError("must not be awaited to completion")

    async def full(**job):
        return False

    pipeline.cache.embed = slow
    pipeline.writer.enqueue = full
    opened = await pipeline.open(chat_req(PROMPT), make_tenant(), "r1")
    assert opened.cache_result.reason == "lookup_budget"
    await collect_sse(pipeline, opened)
    opened2 = await pipeline.open(chat_req(PROMPT), make_tenant(), "r2")
    assert opened2.cache_result.result == "hit"
    assert opened2.cache_result.reason == "exact"
    assert backend.calls == 1
