"""Shared fixtures. Tests never require Redis, Ollama, or the network."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import numpy as np
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from gateway.auth import TenantContext
from gateway.cache import (
    EmbeddingBatcher,
    MemoryFlight,
    MemoryStore,
    SemanticCache,
)
from gateway.config import BackendConfig, Settings, TenantConfig
from gateway.errors import UpstreamError
from gateway.main import create_app
from gateway.metrics import GatewayMetrics
from gateway.pipeline import Pipeline
from gateway.ratelimit import RateLimiter
from gateway.schemas import ChatCompletionRequest, Usage
from gateway.stats import Stats
from gateway.upstream.base import UpstreamEvent


def unit(angle: float, dim: int = 8) -> np.ndarray:
    """A deterministic unit vector; smaller angle == higher cosine."""
    v = np.zeros(dim, dtype=np.float32)
    v[0] = np.cos(angle)
    v[1] = np.sin(angle)
    return v


class ScriptedEmbedder:
    """Maps exact texts to vectors; unknown texts get a stable leftover."""

    def __init__(self, vectors: dict[str, np.ndarray], dim: int = 8) -> None:
        self.vectors = dict(vectors)
        self.dim = dim
        self.id = "scripted:test:8:v1"

    def _unknown(self, text: str) -> np.ndarray:
        h = abs(hash(text))
        angle = ((h % 628) / 100.0) % 6.28
        return unit(angle, self.dim)

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        index = {k.lower(): v for k, v in self.vectors.items()}
        out = []
        for t in texts:
            vec = index.get(t.lower())
            if vec is None:
                low = t.lower()
                for prefix in ("user: ", "user ", "assistant: ", "assistant "):
                    if low.startswith(prefix):
                        vec = index.get(low[len(prefix) :])
                        if vec is not None:
                            break
            out.append(vec if vec is not None else self._unknown(t))
        return out

    async def close(self) -> None:
        return None


def make_batcher(vectors: dict[str, np.ndarray]) -> EmbeddingBatcher:
    return EmbeddingBatcher(ScriptedEmbedder(vectors), 0.5, 8)


def make_settings(**overrides) -> Settings:
    overrides.setdefault("cache_min_chars", 1)
    backends = overrides.pop(
        "backends",
        [
            BackendConfig(
                name="primary",
                kind="ollama",
                base_url="http://127.0.0.1:9101",
                models={"local": "mock-local", "*": "mock-local"},
                priority=0,
                max_concurrency=8,
                admission="spill",
                first_token_timeout_s=5,
                stream_idle_timeout_s=5,
            ),
            BackendConfig(
                name="fallback",
                kind="openai",
                base_url="http://127.0.0.1:9102",
                api_key="mock-key",
                models={"local": "mock-hosted", "*": "mock-hosted"},
                priority=10,
                max_concurrency=8,
                admission="queue",
                first_token_timeout_s=5,
                stream_idle_timeout_s=5,
            ),
        ],
    )
    tenants = overrides.pop(
        "tenants",
        {
            "sk-test": TenantConfig(
                api_key="sk-test",
                tenant="acme",
                rpm=6000,
                tpm=2_000_000,
                request_burst=200,
                token_burst=1_000_000,
            )
        },
    )
    defaults = dict(
        backends=backends,
        tenants=tenants,
        admin_token="test-admin",
        redis_url="",
        cache_threshold=0.84,
        cache_ambiguity_margin=0.0,
        embed_batch_window_ms=0.5,
        embed_batch_max=8,
        log_level="WARNING",
    )
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def tenant() -> TenantContext:
    return TenantContext(
        tenant="acme",
        api_key="sk-test",
        rpm=6000,
        tpm=2_000_000,
        request_burst=200,
        token_burst=1_000_000,
        models=["*"],
    )


def make_tenant(**kw) -> TenantContext:
    base = dict(
        tenant="acme",
        api_key="sk-test",
        rpm=6000,
        tpm=2_000_000,
        request_burst=200,
        token_burst=1_000_000,
        models=["*"],
    )
    base.update(kw)
    return TenantContext(**base)


# ---------------------------------------------------------------------------
# Fake upstream
# ---------------------------------------------------------------------------


async def _events_from_texts(texts: list[str], raise_after: int | None):
    sent = 0
    for text in texts:
        if " " in text:
            first, rest = text.split(" ", 1)
            yield UpstreamEvent(delta={"content": first + " "}, content=first + " ")
            if rest:
                yield UpstreamEvent(delta={"content": rest}, content=rest)
        else:
            yield UpstreamEvent(delta={"content": text}, content=text)
        sent += 1
        if raise_after is not None and sent >= raise_after:
            raise UpstreamError("upstream stalled", kind="idle")
    yield UpstreamEvent(
        delta={},
        finish_reason="stop",
        usage=Usage.make(12, 20),
    )


class FakeHandle:
    def __init__(self, backend: ScriptedBackend) -> None:
        self.backend = backend.name
        self.hosted = bool(getattr(backend, "hosted", False))
        self.fallback_from: list[str] = []
        self._events = _events_from_texts(backend.texts, backend.raise_after)

    async def events(self) -> AsyncIterator[UpstreamEvent]:
        async for ev in self._events:
            yield ev

    async def success(self) -> None:
        return None

    async def failure(self, kind: str, *, count_breaker: bool = True) -> None:
        return None

    async def aclose(self) -> None:
        return None


class ScriptedBackend:
    """A Router replacement that yields canned events."""

    def __init__(
        self,
        texts: list[str] | None = None,
        *,
        fail_first_n: int = 0,
        raise_after: int | None = None,
        name: str = "primary",
    ) -> None:
        self.calls = 0
        self.fail_first_n = fail_first_n
        self.raise_after = raise_after
        self.texts = texts if texts is not None else ["hello world"]
        self.name = name

    async def open(
        self, req: ChatCompletionRequest, model: str, *, allow_hosted: bool = True
    ) -> FakeHandle:
        if not allow_hosted and getattr(self, "hosted", False):
            from gateway.errors import NoBackendAvailable

            raise NoBackendAvailable(model, "hosted excluded by spend cap")
        self.calls += 1
        if self.calls <= self.fail_first_n:
            raise UpstreamError("connection refused", kind="connect")
        return FakeHandle(self)


def make_pipeline(
    settings: Settings,
    vectors: dict[str, np.ndarray],
    backend: ScriptedBackend,
) -> tuple[Pipeline, MemoryStore, EmbeddingBatcher]:
    store = MemoryStore(settings.cache_max_entries, settings.cache_ttl_s)
    batcher = make_batcher(vectors)
    cache = SemanticCache(settings, store, batcher, GatewayMetrics(True), Stats())
    flight = MemoryFlight(True)
    limiter = RateLimiter(settings, GatewayMetrics(True), None)
    pipeline = Pipeline(settings, cache, backend, limiter, flight, GatewayMetrics(True), Stats())
    return pipeline, store, batcher


def chat_req(
    prompt: str,
    *,
    stream: bool = True,
    temperature: float | None = 0.0,
    tools: list | None = None,
    max_tokens: int = 32,
) -> ChatCompletionRequest:
    return ChatCompletionRequest(
        model="local",
        messages=[{"role": "user", "content": prompt}],
        stream=stream,
        temperature=temperature,
        max_tokens=max_tokens,
        stream_options={"include_usage": True},
        tools=tools,
    )


def parse_sse(raw: str) -> dict:
    events: list[dict] = []
    error = None
    done = False
    content: list[str] = []
    usage: dict = {}
    gateway: dict = {}
    lines = raw.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("event:"):
            name = line[6:].strip()
            data = lines[i + 1][5:].strip() if i + 1 < len(lines) else ""
            if name == "error":
                error = data
            i += 2
            continue
        if line.startswith("data:"):
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
            else:
                try:
                    obj = json.loads(data)
                except Exception:
                    obj = {}
                if obj.get("error"):
                    error = obj["error"]
                if obj.get("usage"):
                    usage = obj["usage"]
                if obj.get("gateway"):
                    gateway = obj["gateway"]
                choices = obj.get("choices") or []
                if choices:
                    delta = choices[0].get("delta") or {}
                    if delta.get("content"):
                        content.append(delta["content"])
            i += 1
            continue
        i += 1
    return {
        "done": done,
        "error": error,
        "content": "".join(content),
        "usage": usage,
        "gateway": gateway,
        "events": events,
        "raw": raw,
    }


async def collect_sse(pipeline: Pipeline, opened) -> dict:
    parts: list[bytes] = []
    async for chunk in pipeline.sse(opened):
        parts.append(chunk)
    return parse_sse(b"".join(parts).decode())


@pytest_asyncio.fixture
async def app_client():
    settings = make_settings()
    app = create_app(
        settings,
        store_override=MemoryStore(2000, 3600),
        embedder_override=ScriptedEmbedder({}),
        redis_override=None,
        start_health_loop=False,
    )
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield app, client
