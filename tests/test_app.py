
import pytest
from httpx import ASGITransport, AsyncClient

from gateway.cache import MemoryStore
from gateway.main import create_app
from tests.conftest import ScriptedBackend, ScriptedEmbedder, make_settings, unit


async def test_healthz(app_client):
    app, client = app_client
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


async def test_readyz(app_client):
    app, client = app_client
    r = await client.get("/readyz")
    assert r.status_code in (200, 503)
    body = r.json()
    assert "embedder" in body
    assert "backends" in body


async def test_missing_api_key_401(app_client):
    app, client = app_client
    r = await client.post(
        "/v1/chat/completions",
        json={"model": "local", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_api_key"


async def test_bad_api_key_401(app_client):
    app, client = app_client
    r = await client.post(
        "/v1/chat/completions",
        headers={"authorization": "Bearer wrong"},
        json={"model": "local", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 401


async def test_admin_requires_token(app_client):
    app, client = app_client
    r = await client.get("/admin/stats")
    assert r.status_code == 403
    r = await client.get("/admin/stats", headers={"x-admin-token": "wrong"})
    assert r.status_code == 403


async def test_admin_stats_and_config(app_client):
    app, client = app_client
    h = {"x-admin-token": "test-admin"}
    r = await client.get("/admin/stats", headers=h)
    assert r.status_code == 200
    assert "cache" in r.json()
    r = await client.get("/admin/config", headers=h)
    assert r.status_code == 200
    cfg = r.json()
    assert cfg["cache"]["threshold"] == pytest.approx(0.84)
    assert len(cfg["backends"]) == 2


async def test_admin_reset(app_client):
    app, client = app_client
    h = {"x-admin-token": "test-admin"}
    r = await client.post("/admin/reset?flush_cache=true", headers=h)
    assert r.status_code == 200
    assert r.json()["reset"] is True


async def test_validation_error(app_client):
    app, client = app_client
    r = await client.post(
        "/v1/chat/completions",
        headers={"authorization": "Bearer sk-test"},
        json={"model": "local", "messages": []},
    )
    assert r.status_code == 400


async def test_models_list(app_client):
    app, client = app_client
    r = await client.get("/v1/models", headers={"authorization": "Bearer sk-test"})
    assert r.status_code == 200
    ids = [m["id"] for m in r.json()["data"]]
    assert "mock-local" in ids


async def test_metrics_exposed(app_client):
    app, client = app_client
    r = await client.get("/metrics")
    assert r.status_code == 200
    assert "gateway_" in r.text


async def test_dashboard_redirect(app_client):
    app, client = app_client
    r = await client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)


async def test_chat_stream_end_to_end(app_client):
    """Full HTTP SSE against a scripted backend swapped into the pipeline."""
    app, client = app_client
    # Swap the router for a scripted backend so we do not dial 9101.
    backend = ScriptedBackend(["hello from mock"])
    app.state.pipeline.router = backend

    r = await client.post(
        "/v1/chat/completions",
        headers={"authorization": "Bearer sk-test", "accept": "text/event-stream"},
        json={
            "model": "local",
            "messages": [{"role": "user", "content": "say hi"}],
            "stream": True,
            "temperature": 0,
            "stream_options": {"include_usage": True},
        },
    )
    assert r.status_code == 200
    assert r.headers["x-gateway-cache"] == "miss"
    text = r.text
    assert "hello" in text
    assert "[DONE]" in text
    # Second identical request should hit the cache.
    r2 = await client.post(
        "/v1/chat/completions",
        headers={"authorization": "Bearer sk-test", "accept": "text/event-stream"},
        json={
            "model": "local",
            "messages": [{"role": "user", "content": "say hi"}],
            "stream": True,
            "temperature": 0,
        },
    )
    assert r2.status_code == 200
    assert r2.headers["x-gateway-cache"] == "hit"
    assert backend.calls == 1


async def test_chat_cache_bypass_header(app_client):
    app, client = app_client
    backend = ScriptedBackend(["unique answer"])
    app.state.pipeline.router = backend
    headers = {"authorization": "Bearer sk-test", "x-gateway-cache-bypass": "1"}
    body = {
        "model": "local",
        "messages": [{"role": "user", "content": "bypass me"}],
        "stream": True,
        "temperature": 0,
    }
    r1 = await client.post("/v1/chat/completions", headers=headers, json=body)
    r2 = await client.post("/v1/chat/completions", headers=headers, json=body)
    assert r1.headers["x-gateway-cache"] == "bypass"
    assert r2.headers["x-gateway-cache"] == "bypass"
    assert backend.calls == 2


async def test_flush_endpoint_proves_empty_cache(app_client):
    app, client = app_client
    backend = ScriptedBackend(["flush me"])
    app.state.pipeline.router = backend
    body = {
        "model": "local",
        "messages": [{"role": "user", "content": "flush this prompt"}],
        "stream": True,
        "temperature": 0,
    }
    auth = {"authorization": "Bearer sk-test"}
    r = await client.post("/v1/chat/completions", headers=auth, json=body)
    assert r.headers["x-gateway-cache"] == "miss"
    admin = {"x-admin-token": "test-admin"}
    r = await client.post("/admin/cache/flush", headers=admin)
    assert r.status_code == 200, r.text
    flush = r.json()
    assert flush["clean"] is True
    assert flush["entries_after_flush"] == 0
    assert flush["aliases_after_flush"] == 0
    assert flush["writer_drained"] is True
    assert flush["writer_pending"] == 0
    assert flush["cluster_writer_pending"] == 0
    assert flush["generation"]["global"] >= 1
    # The exact prompt must miss again after a flush.
    r = await client.post("/v1/chat/completions", headers=auth, json=body)
    assert r.headers["x-gateway-cache"] == "miss"
    assert backend.calls == 2


async def test_exact_mode_disables_semantic_lookup():
    vectors = {
        "how does a token bucket work": unit(0.10),
        "explain the token bucket algorithm": unit(0.18),
        "describe the token bucket algorithm": unit(0.13),
    }
    app = create_app(
        make_settings(),
        store_override=MemoryStore(200, 3600),
        embedder_override=ScriptedEmbedder(vectors),
        redis_override=None,
        start_health_loop=False,
    )
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            backend = ScriptedBackend(["token bucket answer"])
            app.state.pipeline.router = backend
            auth = {"authorization": "Bearer sk-test"}

            def body(prompt):
                return {
                    "model": "local",
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": True,
                    "temperature": 0,
                }

            seed = "how does a token bucket work"
            r = await client.post("/v1/chat/completions", headers=auth, json=body(seed))
            assert r.headers["x-gateway-cache"] == "miss"
            assert r.headers["x-gateway-cache-mode"] == "semantic"

            exact = {**auth, "x-gateway-cache-mode": "exact"}
            # A close paraphrase must not be found by embedding in exact mode.
            paraphrase = "explain the token bucket algorithm"
            r = await client.post(
                "/v1/chat/completions", headers=exact, json=body(paraphrase)
            )
            assert r.headers["x-gateway-cache"] == "miss"
            assert r.headers["x-gateway-cache-reason"] == "semantic_disabled"

            # The same text is an exact hit in exact mode.
            r = await client.post("/v1/chat/completions", headers=exact, json=body(seed))
            assert r.headers["x-gateway-cache"] == "hit"
            assert r.headers["x-gateway-cache-mode"] == "exact"

            # Semantic mode finds a paraphrase that exact mode had to miss.
            near = "describe the token bucket algorithm"
            r = await client.post("/v1/chat/completions", headers=auth, json=body(near))
            assert r.headers["x-gateway-cache"] == "hit"
            assert r.headers["x-gateway-cache-reason"] == "semantic"


async def test_lookup_budget_exceeded_sets_reason_header():
    """A timed-out embedding lookup must surface as x-gateway-cache-reason: lookup_budget."""
    import asyncio

    # An embedder whose embed_batch sleeps longer than the 1 ms budget.
    class SlowEmbedder(ScriptedEmbedder):
        async def embed_batch(self, texts):
            await asyncio.sleep(0.5)
            return await super().embed_batch(texts)

    settings = make_settings(cache_lookup_budget_ms=1)  # 1 ms → always times out
    app = create_app(
        settings,
        store_override=MemoryStore(200, 3600),
        embedder_override=SlowEmbedder({}),
        redis_override=None,
        start_health_loop=False,
    )
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            backend = ScriptedBackend(["lookup budget answer"])
            app.state.pipeline.router = backend
            auth = {"authorization": "Bearer sk-test"}
            body = {
                "model": "local",
                "messages": [{"role": "user", "content": "budget test prompt"}],
                "stream": True,
                "temperature": 0,
            }
            r = await client.post("/v1/chat/completions", headers=auth, json=body)
            assert r.status_code == 200
            assert r.headers["x-gateway-cache"] == "miss"
            assert r.headers.get("x-gateway-cache-reason") == "lookup_budget"


async def test_bypass_header_sets_reason_header(app_client):
    """A cache-bypass request must expose x-gateway-cache-reason: bypass_header."""
    app, client = app_client
    backend = ScriptedBackend(["bypass answer"])
    app.state.pipeline.router = backend
    headers = {
        "authorization": "Bearer sk-test",
        "x-gateway-cache-bypass": "1",
    }
    body = {
        "model": "local",
        "messages": [{"role": "user", "content": "bypass reason test"}],
        "stream": True,
        "temperature": 0,
    }
    r = await client.post("/v1/chat/completions", headers=headers, json=body)
    assert r.status_code == 200
    assert r.headers["x-gateway-cache"] == "bypass"
    # bypass_header is the reason code the pipeline sets for x-gateway-cache-bypass:1
    assert r.headers.get("x-gateway-cache-reason") == "bypass_header"


async def test_n_greater_than_one_is_rejected(app_client):
    app, client = app_client
    r = await client.post(
        "/v1/chat/completions",
        headers={"authorization": "Bearer sk-test"},
        json={"model": "local", "n": 3, "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 400
    assert "n=1" in r.json()["error"]["message"]
