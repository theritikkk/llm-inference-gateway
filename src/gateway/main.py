from __future__ import annotations

import asyncio
import hmac
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import RedirectResponse, StreamingResponse

from . import __version__
from .auth import (
    TenantContext,
    client_ip,
    request_is_https,
    require_admin,
    tenant_from_request,
)
from .cache import (
    CacheWriter,
    EmbeddingBatcher,
    MemoryFlight,
    MemoryStore,
    RedisFlight,
    RedisStore,
    SemanticCache,
    build_embedding_provider,
)
from .cache.text import normalize, system_fingerprint
from .config import Settings, load_dotenv
from .errors import GatewayError
from .logging_setup import setup_logging
from .metrics import GatewayMetrics
from .pipeline import Pipeline
from .ratelimit import HostedBudget, RateLimiter
from .router import Router
from .schemas import ChatCompletionRequest
from .sessions import LoginThrottle, SessionStore
from .stats import Stats

try:
    from redis.asyncio import Redis
except Exception:  # pragma: no cover
    Redis = None  # type: ignore[assignment,misc]

log = logging.getLogger("gateway")


async def _try_connect_redis(url: str):
    """Return a connected client, or None if Redis is not reachable."""
    candidate = Redis.from_url(
        url,
        encoding="utf-8",
        decode_responses=False,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
    )
    try:
        if await asyncio.wait_for(candidate.ping(), timeout=2.0):
            return candidate
    except Exception as exc:
        log.debug("redis ping failed: %s", exc)
    try:
        await candidate.aclose()
    except Exception:
        pass
    return None


class CacheLookupBody(BaseModel):
    prompt: str
    model: str = "*"
    tenant: str = "debug"
    system_fingerprint: str = ""


_ERROR_SCHEMA = {
    "type": "object",
    "properties": {
        "error": {
            "type": "object",
            "properties": {
                "message": {"type": "string"},
                "type": {"type": "string"},
                "param": {"type": ["string", "null"]},
                "code": {"type": ["string", "null"]},
            },
            "required": ["message", "type"],
        }
    },
    "required": ["error"],
}
_ERROR_RESPONSE = {
    "description": "Invalid request (OpenAI error shape)",
    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/GatewayError"}}},
}


def _openapi(app: FastAPI) -> dict:
    """FastAPI's schema, corrected to what the gateway actually returns.

    Validation errors are answered with 400 and the OpenAI error shape (see
    validation_handler), not FastAPI's default 422 HTTPValidationError.
    """
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi

    schema = get_openapi(
        title=app.title, version=app.version, description=app.description, routes=app.routes
    )
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    components["GatewayError"] = _ERROR_SCHEMA
    for path in schema.get("paths", {}).values():
        for op in path.values():
            responses = op.get("responses", {})
            if responses.pop("422", None) is not None:
                responses.setdefault("400", _ERROR_RESPONSE)
    for unused in ("HTTPValidationError", "ValidationError"):
        components.pop(unused, None)
    app.openapi_schema = schema
    return schema


class ClientGone(Exception):
    """The client disconnected before a backend started its request."""


async def _unless_disconnected(request: Request, opening):
    """Await `opening`, but give up as soon as the client disconnects.

    uvicorn does not cancel a handler when its client goes away, so a request
    waiting in a backend queue would otherwise stay there, take a slot later
    and make the backend start work nobody will read. The body has already
    been read, so the next `receive()` returns only `http.disconnect`.
    """
    task = asyncio.ensure_future(opening)
    watcher = asyncio.ensure_future(_wait_disconnect(request))
    try:
        await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        task.cancel()
        watcher.cancel()
        raise
    if task.done():
        watcher.cancel()
        return task.result()
    task.cancel()
    try:
        await task
    except BaseException:
        pass
    request.app.state.metrics.client_gone_waiting.inc()
    raise ClientGone


async def _wait_disconnect(request: Request) -> None:
    while True:
        message = await request.receive()
        if message.get("type") == "http.disconnect":
            return


def create_app(
    settings: Settings | None = None,
    *,
    store_override=None,
    embedder_override=None,
    redis_override=None,
    start_health_loop: bool = True,
) -> FastAPI:
    if settings is None:
        load_dotenv()
        settings = Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging(settings.log_level, settings.log_format)
        metrics = GatewayMetrics(settings.metrics_enabled)
        stats = Stats(settings.recent_requests_buffer)
        app.state.metrics = metrics
        app.state.stats = stats
        app.state.started_at = time.time()

        redis_client = redis_override
        redis_ok = False
        if redis_client is not None:
            try:
                redis_ok = bool(await asyncio.wait_for(redis_client.ping(), timeout=2.0))
            except Exception as exc:
                log.warning("redis ping failed: %s", exc)
                redis_client = None
        elif settings.redis_url and Redis is not None:
            redis_client = await _try_connect_redis(settings.redis_url)
            redis_ok = redis_client is not None
            if redis_client is None:
                log.warning(
                    "redis unavailable; falling back to in-process store and "
                    "retrying in the background"
                )

        if store_override is not None:
            store = store_override
        elif redis_client is not None:
            store = RedisStore(
                # Cache entries live in their own instance when configured, so
                # an LRU eviction policy can never drop rate-limit counters or
                # flight locks.
                settings.redis_cache_url or settings.redis_url,
                max_entries=settings.cache_max_entries,
                ttl_s=settings.cache_ttl_s,
            )
        else:
            store = MemoryStore(settings.cache_max_entries, settings.cache_ttl_s)

        if embedder_override is not None:
            provider = embedder_override
        else:
            provider = await build_embedding_provider(settings)

        batcher = EmbeddingBatcher(
            provider,
            settings.embed_batch_window_ms,
            settings.embed_batch_max,
            on_batch=metrics.embedding_batch.observe,
            on_wait=metrics.embedding_queue_seconds.observe,
            on_drop=metrics.embedding_dropped.inc,
        )
        await batcher.start()

        async def _queue_depth() -> None:
            while True:
                metrics.embedding_queue_depth.set(batcher.qsize())
                await asyncio.sleep(0.5)

        depth_task = asyncio.create_task(_queue_depth(), name="embed-depth")
        cache = SemanticCache(settings, store, batcher, metrics, stats)
        writer = CacheWriter(
            cache,
            workers=settings.cache_write_workers,
            maxsize=settings.cache_write_queue_max,
        )
        await writer.start()

        if settings.singleflight_enabled and redis_client is not None:
            flight: MemoryFlight | RedisFlight = RedisFlight(redis_client, enabled=True)
        else:
            flight = MemoryFlight(enabled=settings.singleflight_enabled)

        limiter = RateLimiter(settings, metrics, redis_client)
        router = Router(settings, metrics)
        router.loop_store = redis_client
        if start_health_loop:
            await router.start_health_loop()
        pipeline = Pipeline(
            settings, cache, router, limiter, flight, metrics, stats, HostedBudget(), writer
        )

        metrics.set_build_info(
            version=__version__,
            embedder=provider.id,
            cache_scope=settings.cache_scope,
            cache_threshold=str(settings.cache_threshold),
        )
        app.state.redis = redis_client
        app.state.redis_ok = redis_ok
        app.state.sessions = SessionStore(redis_client)
        app.state.login_throttle = LoginThrottle()
        app.state.store = store
        app.state.embedder = provider
        app.state.batcher = batcher
        app.state.cache = cache
        app.state.writer = writer
        app.state.flight = flight
        app.state.limiter = limiter
        app.state.router = router
        app.state.pipeline = pipeline

        async def _attach_redis(client) -> None:
            """Promote in-process fallbacks to Redis once it becomes reachable."""
            app.state.redis = client
            app.state.redis_ok = True
            if store_override is None and isinstance(app.state.store, MemoryStore):
                new_store = RedisStore(
                    settings.redis_cache_url or settings.redis_url,
                    max_entries=settings.cache_max_entries,
                    ttl_s=settings.cache_ttl_s,
                )
                old_store = app.state.store
                cache.backend = new_store
                app.state.store = new_store
                try:
                    await old_store.close()
                except Exception:
                    pass
            if settings.singleflight_enabled:
                new_flight = RedisFlight(client, enabled=True)
                pipeline.flight = new_flight
                app.state.flight = new_flight
            limiter.attach_redis(client)
            app.state.sessions.redis = client

        async def _redis_reconnect() -> None:
            delay = settings.redis_reconnect_initial_s
            while True:
                await asyncio.sleep(delay)
                client = await _try_connect_redis(settings.redis_url)
                if client is None:
                    delay = min(delay * 2, settings.redis_reconnect_max_s)
                    continue
                await _attach_redis(client)
                log.info("redis reachable again; switched cache, flight and limiter to redis")
                return

        reconnect_task: asyncio.Task | None = None
        if (
            redis_client is None
            and redis_override is None
            and settings.redis_url
            and Redis is not None
            and settings.redis_reconnect_initial_s > 0
        ):
            reconnect_task = asyncio.create_task(_redis_reconnect(), name="redis-reconnect")

        log.info(
            "gateway ready",
            extra={
                "embedder": provider.id,
                "backends": [b.name for b in settings.backends if b.enabled],
                "cache_scope": settings.cache_scope,
                "cache_threshold": settings.cache_threshold,
                "redis": bool(redis_client),
            },
        )
        try:
            yield
        finally:
            depth_task.cancel()
            if reconnect_task is not None:
                reconnect_task.cancel()
            redis_client = app.state.redis
            await writer.close()
            await router.close()
            await batcher.close()
            try:
                await store.close()
            except Exception:
                pass
            if redis_client is not None:
                try:
                    await redis_client.aclose()
                except Exception:
                    pass

    app = FastAPI(
        title="LLM Inference Gateway",
        version=__version__,
        description="OpenAI-compatible streaming gateway with semantic caching and per-tenant limits.",
        docs_url="/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.openapi = lambda: _openapi(app)  # type: ignore[method-assign]

    @app.exception_handler(GatewayError)
    async def gateway_error_handler(request: Request, exc: GatewayError) -> JSONResponse:
        headers = dict(exc.headers)
        if exc.status_code == 401:
            headers.setdefault("www-authenticate", "Bearer")
        return JSONResponse(exc.body(), status_code=exc.status_code, headers=headers)

    @app.exception_handler(ClientGone)
    async def client_gone_handler(request: Request, exc: ClientGone) -> JSONResponse:
        # Nobody reads this; 499 (nginx's "client closed request") keeps the
        # access log and metrics honest about why the request ended.
        return JSONResponse(
            {"error": {"message": "client disconnected while waiting", "code": "client_gone"}},
            status_code=499,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Framework errors (malformed JSON body, 404, 405) in the same OpenAI
        # error shape as everything else, not FastAPI's {"detail": ...}.
        err = GatewayError(
            exc.status_code,
            str(exc.detail),
            code="invalid_request" if exc.status_code == 400 else None,
        )
        return JSONResponse(err.body(), status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first.get("loc", []))
        message = first.get("msg", "invalid request")
        return JSONResponse(
            {
                "error": {
                    "message": f"{loc}: {message}" if loc else message,
                    "type": "invalid_request_error",
                    "param": loc or None,
                    "code": "invalid_request",
                }
            },
            status_code=400,
        )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:24]}"
        request.state.request_id = request_id
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > settings.max_request_bytes:
            return JSONResponse(
                {
                    "error": {
                        "message": "request body too large",
                        "type": "invalid_request_error",
                        "code": "body_too_large",
                    }
                },
                status_code=413,
            )
        started = time.perf_counter()
        request.state.started_at = started
        if hasattr(request.app.state, "metrics"):
            request.app.state.metrics.inflight.inc()
        try:
            response = await call_next(request)
        finally:
            if hasattr(request.app.state, "metrics"):
                request.app.state.metrics.inflight.dec()
        response.headers["x-request-id"] = request_id
        response.headers["x-gateway-version"] = __version__
        response.headers["server-timing"] = (
            f"gateway;dur={(time.perf_counter() - started) * 1000:.2f}"
        )
        return response

    @app.post(
        "/v1/chat/completions",
        responses={
            200: {
                "description": "A completion, or an SSE stream when stream=true",
                # Events are JSON chunks, then the literal [DONE].
                "content": {"text/event-stream": {}},
            }
        },
    )
    async def chat_completions(
        body: ChatCompletionRequest,
        request: Request,
        tenant: TenantContext = Depends(tenant_from_request),
    ):
        pipeline: Pipeline = request.app.state.pipeline
        if not tenant.allows_model(body.model):
            raise GatewayError(
                403,
                f"tenant {tenant.tenant!r} is not allowed to use model {body.model!r}",
                code="model_not_allowed",
                type="permission_error",
            )
        bypass = request.headers.get("x-gateway-cache-bypass", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        cache_mode = request.headers.get("x-gateway-cache-mode", "").strip().lower()
        if cache_mode not in {"", "semantic", "exact"}:
            raise GatewayError(
                400,
                "x-gateway-cache-mode must be semantic|exact",
                code="invalid_cache_mode",
                type="invalid_request_error",
            )
        request_id: str = request.state.request_id
        opening = pipeline.open(
            body,
            tenant,
            request_id,
            t0=request.state.started_at if hasattr(request.state, "started_at") else None,
            bypass_cache=bypass,
            cache_mode=cache_mode or None,
            loop_check=request.headers.get("x-gateway-loop-check", "").strip().lower()
            not in {"0", "false", "no", "off"},
        )
        if request.app.state.settings.cancel_on_disconnect:
            opened = await _unless_disconnected(request, opening)
        else:
            opened = await opening
        if body.stream:
            headers = {
                **opened.headers(),
                "cache-control": "no-cache",
                "x-accel-buffering": "no",
                "connection": "keep-alive",
            }
            return StreamingResponse(
                pipeline.sse(opened),
                media_type="text/event-stream",
                headers=headers,
            )
        response = await pipeline.collect(opened)
        return JSONResponse(response.model_dump(exclude_none=True), headers=opened.headers())

    @app.get("/v1/models")
    async def list_models(request: Request, tenant: TenantContext = Depends(tenant_from_request)):
        settings: Settings = request.app.state.settings
        names: set[str] = set()
        for backend in settings.backends:
            if not backend.enabled:
                continue
            for logical, upstream in backend.models.items():
                names.add(upstream if logical == "*" else logical)
        return {
            "object": "list",
            "data": [
                {
                    "id": name,
                    "object": "model",
                    "created": 0,
                    "owned_by": "gateway",
                }
                for name in sorted(names)
                if tenant.allows_model(name)
            ],
        }

    @app.get(
        "/metrics",
        response_class=PlainTextResponse,
        responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}},
    )
    async def metrics_endpoint(request: Request):
        payload, content_type = request.app.state.metrics.render()
        return PlainTextResponse(content=payload, media_type=content_type)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "version": __version__}

    @app.get("/readyz")
    async def readyz(request: Request):
        redis_ok = request.app.state.redis_ok
        backends = request.app.state.router.snapshot()
        any_healthy = any(b["healthy"] for b in backends.values())
        any_closed = any(b["circuit"]["state"] != "open" for b in backends.values())
        status = 200 if (any_closed or any_healthy) else 503
        if settings.redis_required_for_ready and settings.redis_url and not redis_ok:
            # Keep this replica out of the Service until Redis is attached, so
            # it never serves with per-pod rate limits and cache.
            status = 503
        return JSONResponse(
            {
                "status": "ready" if status == 200 else "degraded",
                "redis": redis_ok,
                "embedder": request.app.state.embedder.id,
                "cache": "redis" if isinstance(request.app.state.store, RedisStore) else "memory",
                "backends": {
                    k: {"healthy": v["healthy"], "circuit": v["circuit"]["state"]}
                    for k, v in backends.items()
                },
            },
            status_code=status,
        )

    @app.get("/admin/stats")
    async def admin_stats(request: Request, _: None = Depends(require_admin)):
        stats: Stats = request.app.state.stats
        snapshot = stats.snapshot()
        snapshot["backends_runtime"] = request.app.state.router.snapshot()
        snapshot["embedder"] = request.app.state.embedder.id
        snapshot["redis"] = request.app.state.redis_ok
        snapshot["embedding_queue_depth"] = request.app.state.batcher.qsize()
        snapshot["cache_config"] = {
            "enabled": settings.cache_enabled,
            "mode": settings.cache_mode,
            "scope": settings.cache_scope,
            "threshold": settings.cache_threshold,
            "ambiguity_margin": settings.cache_ambiguity_margin,
            "singleflight": settings.singleflight_enabled,
            "max_temperature": settings.cache_max_temperature,
            "single_turn_only": settings.cache_single_turn_only,
        }
        cache: SemanticCache = request.app.state.cache
        writer: CacheWriter = request.app.state.writer
        writers = await writer.pending_by_writer()
        snapshot["cache_store"] = {
            "entries": await cache.count_all(),
            "aliases": await cache.alias_count_all(),
            "generation": await cache.global_generation(),
            "writer_queue_depth": writer.qsize(),
            "writer_pending": writer.pending,
            "cluster_writer_pending": sum(writers.values()),
            "writers": writers,
            "stale_writes": snapshot.get("counters", {}).get("cache_stale_writes", 0),
        }
        return snapshot

    @app.get("/admin/config")
    async def admin_config(request: Request, _: None = Depends(require_admin)):
        return {
            "version": __version__,
            "embedder": request.app.state.embedder.id,
            "embedding_dim": request.app.state.embedder.dim,
            "cache": {
                "enabled": settings.cache_enabled,
                "mode": settings.cache_mode,
                "scope": settings.cache_scope,
                "threshold": settings.cache_threshold,
                "margin": settings.cache_ambiguity_margin,
                "ttl_s": settings.cache_ttl_s,
                "max_entries": settings.cache_max_entries,
                "candidates": settings.cache_candidates,
                "singleflight": settings.singleflight_enabled,
                "singleflight_window": settings.singleflight_window,
                "max_temperature": settings.cache_max_temperature,
                "single_turn_only": settings.cache_single_turn_only,
                # Effective values, so an artifact can record what actually ran.
                "lookup_budget_ms": settings.cache_lookup_budget_ms,
                "alias_ttl_s": settings.cache_alias_ttl_s,
                "write_workers": settings.cache_write_workers,
                "write_queue_max": settings.cache_write_queue_max,
                "flush_drain_timeout_s": settings.cache_flush_drain_timeout_s,
            },
            "backends": [
                {
                    "name": b.name,
                    "kind": b.kind,
                    "base_url": b.base_url,
                    "models": b.models,
                    "priority": b.priority,
                    "max_concurrency": b.max_concurrency,
                    "admission": b.admission,
                }
                for b in settings.backends
                if b.enabled
            ],
            "ratelimit": {
                "enabled": settings.ratelimit_enabled,
                "fail_open": settings.ratelimit_fail_open,
            },
        }

    @app.post("/admin/cache/lookup")
    async def admin_cache_lookup(
        body: CacheLookupBody, request: Request, _: None = Depends(require_admin)
    ):
        cache: SemanticCache = request.app.state.cache
        fp = body.system_fingerprint or system_fingerprint([], None)
        ns = cache.namespace(body.model, body.tenant, fp)
        text = normalize(body.prompt)
        vec = await cache.embed(text)
        result = await cache.lookup_vector(ns, text, vec)
        entry = result.entry
        return {
            "result": result.result,
            "reason": result.reason,
            "similarity": result.similarity,
            "second_similarity": result.second_similarity,
            "namespace": ns,
            "matched": None
            if entry is None
            else {
                "text": entry.text,
                "backend": entry.backend,
                "model": entry.model,
                "age_s": round(time.time() - entry.created_at, 1),
                "hits": entry.hits,
            },
        }

    async def _flush_cache(request: Request, namespace: str | None) -> dict:
        """Flush, drain writers on every replica, and prove the cache is empty.

        The epoch lives in Redis, so a writer on either gateway replica drops
        its pre-flush work even though this request reaches only one replica.
        The drain also uses the shared writer registry: the other replica's
        in-flight jobs still consume the embedder, so waiting only for the
        local queue would let the previous arm bleed into the next one.
        """
        cache: SemanticCache = request.app.state.cache
        writer: CacheWriter = request.app.state.writer
        removed = await cache.flush(namespace)
        drained = await writer.drain(settings.cache_flush_drain_timeout_s)
        writers = await writer.pending_by_writer()
        if namespace is None:
            entries = await cache.count_all()
            aliases = await cache.alias_count_all()
            generation = {"global": await cache.global_generation()}
        else:
            entries = await cache.count(namespace)
            aliases = await cache.alias_count(namespace)
            generation = (await cache.generation(namespace)).as_dict()
        clean = bool(drained and not writers and entries == 0 and aliases == 0)
        return {
            "flushed": removed,
            "namespace": namespace,
            "entries_after_flush": entries,
            "aliases_after_flush": aliases,
            "generation": generation,
            "writer_drained": drained,
            "writer_pending": writer.pending,
            "cluster_writer_pending": sum(writers.values()),
            "writers": writers,
            "clean": clean,
        }

    @app.post("/admin/cache/flush")
    async def admin_cache_flush(
        request: Request, namespace: str | None = None, _: None = Depends(require_admin)
    ):
        result = await _flush_cache(request, namespace)
        return JSONResponse(result, status_code=200 if result["clean"] else 503)

    @app.post("/admin/reset")
    async def admin_reset(
        request: Request, flush_cache: bool = False, _: None = Depends(require_admin)
    ):
        flush_result = await _flush_cache(request, None) if flush_cache else None
        request.app.state.stats.reset()
        payload: dict = {
            "reset": True,
            "cache_flushed": flush_result["flushed"] if flush_result else 0,
        }
        if flush_result is not None:
            payload["cache_flush"] = flush_result
        return JSONResponse(
            payload,
            status_code=200 if flush_result is None or flush_result["clean"] else 503,
        )

    @app.get("/admin/backends")
    async def admin_backends(request: Request, _: None = Depends(require_admin)):
        return request.app.state.router.snapshot()

    @app.post(
        "/admin/login",
        responses={
            400: _ERROR_RESPONSE,
            403: {"description": "Wrong admin token", "content": {"application/json": {}}},
            429: {"description": "Too many login attempts", "content": {"application/json": {}}},
        },
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {"token": {"type": "string"}},
                            "required": ["token"],
                        }
                    }
                },
            }
        },
    )
    async def admin_login(request: Request):
        """Exchange the admin token for a random session id in an HttpOnly cookie.

        The cookie never contains the admin token. Attempts are throttled per
        client IP, and the cookie is Secure when the request arrived over HTTPS.
        """
        ip = client_ip(request, settings.trusted_proxies)
        throttle: LoginThrottle = request.app.state.login_throttle
        if not throttle.allowed(ip):
            retry = throttle.retry_after(ip)
            return JSONResponse(
                {"error": "too many login attempts", "retry_after_s": retry},
                status_code=429,
                headers={"retry-after": str(retry)},
            )

        # JSON only. The old form fallback needed python-multipart, which is
        # not a dependency, so any non-JSON body crashed into a 500.
        try:
            body = await request.json()
        except Exception:
            body = None
        if not isinstance(body, dict):
            raise GatewayError(
                400,
                'login body must be a JSON object: {"token": "..."}',
                code="invalid_request",
                param="body",
            )
        token = str(body.get("token", ""))
        if not token or not hmac.compare_digest(token, settings.admin_token):
            throttle.record(ip)
            return JSONResponse({"error": "invalid admin token"}, status_code=403)

        sid = await request.app.state.sessions.create()
        response = JSONResponse({"ok": True})
        secure = request_is_https(request, settings.trusted_proxies)
        response.set_cookie(
            "gw_admin",
            sid,
            httponly=True,
            samesite="strict",
            secure=secure,
            max_age=8 * 3600,
            path="/",
        )
        return response

    @app.post("/admin/logout")
    async def admin_logout(request: Request):
        sid = request.cookies.get("gw_admin", "")
        if sid:
            await request.app.state.sessions.revoke(sid)
        response = JSONResponse({"ok": True})
        response.delete_cookie("gw_admin", path="/")
        return response

    @app.post("/admin/cache/alias/delete")
    async def admin_cache_alias_delete(
        body: CacheLookupBody, request: Request, _: None = Depends(require_admin)
    ):
        """Delete a bad alias. The primary entry it points at is untouched."""
        cache: SemanticCache = request.app.state.cache
        fp = body.system_fingerprint or system_fingerprint([], None)
        ns = cache.namespace(body.model, body.tenant, fp)
        removed = await cache.delete_alias(ns, normalize(body.prompt))
        return {"deleted": removed, "namespace": ns}

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard(request: Request):
        # Unauthenticated visitors get the login form, never the data view.
        authed = False
        token = request.headers.get("x-admin-token", "")
        if token and hmac.compare_digest(token, settings.admin_token):
            authed = True
        sid = request.cookies.get("gw_admin", "")
        if not authed and sid:
            authed = await request.app.state.sessions.valid(sid)
        path = Path(__file__).parent / "web" / ("dashboard.html" if authed else "login.html")
        return HTMLResponse(path.read_text())

    @app.get(
        "/",
        response_class=RedirectResponse,
        status_code=307,
        responses={
            200: {"description": "The dashboard, after the redirect", "content": {"text/html": {}}}
        },
    )
    async def root():
        return RedirectResponse("/dashboard")

    return app
