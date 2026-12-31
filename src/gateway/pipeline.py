"""Request orchestration: cache → single-flight → router → stream.

The central invariant: we do not commit an HTTP status until we have either a
cache entry or the first *meaningful* upstream token. Everything after that
point is an in-band problem, because headers are already on the wire.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from . import jsonutil
from .auth import TenantContext
from .cache import (
    CacheEntry,
    CacheGeneration,
    CacheWriter,
    LookupResult,
    MemoryFlight,
    RedisFlight,
    SemanticCache,
)
from .cache.text import (
    conversation_text,
    flight_hash,
    is_single_turn,
    system_fingerprint,
)
from .config import Settings
from .errors import GatewayError, NoBackendAvailable, UpstreamError
from .metrics import GatewayMetrics
from .ratelimit import HostedBudget, RateLimiter
from .router import Router, StreamHandle
from .schemas import ChatCompletionRequest, ChatCompletionResponse, Choice, GatewayMeta, Usage
from .stats import RequestRecord, Stats
from .upstream.base import UpstreamEvent, estimate_tokens

log = logging.getLogger("gateway.pipeline")


@dataclass
class Opened:
    request_id: str
    req: ChatCompletionRequest
    tenant: TenantContext
    created: int
    t0: float
    prompt_text: str
    prompt_tokens: int
    namespace: str
    cache_result: LookupResult
    entry: CacheEntry | None = None
    handle: StreamHandle | None = None
    ticket: Any | None = None
    ttft_ms: float | None = None
    finalized: bool = False
    fallback_from: list[str] = field(default_factory=list)
    rate_headers: dict[str, str] = field(default_factory=dict)
    cache_scope: str = "tenant"
    cache_mode: str = "semantic"
    cache_generation: CacheGeneration | None = None
    loop_retries: int = 0

    @property
    def cache_label(self) -> str:
        if self.cache_result.result == "hit":
            return "hit"
        if self.cache_result.result == "disabled":
            return "disabled"
        if self.cache_result.result == "bypass":
            return "bypass"
        return "miss"

    @property
    def backend(self) -> str:
        if self.entry is not None:
            return "cache"
        return self.handle.backend if self.handle else "none"

    @property
    def upstream_calls(self) -> int:
        if self.handle is None:
            return 0
        return (
            1
            + len(self.fallback_from)
            + getattr(self.handle, "blank_retries", 0)
            + self.loop_retries
        )

    def meta(self, usage: Usage, total_ms: float, truncated: bool = False) -> GatewayMeta:
        return GatewayMeta(
            request_id=self.request_id,
            cache=self.cache_label,  # type: ignore[arg-type]
            cache_similarity=self.cache_result.similarity,
            backend=self.backend,
            upstream_calls=self.upstream_calls,
            ttft_ms=round(self.ttft_ms, 2) if self.ttft_ms is not None else None,
            total_ms=round(total_ms, 2),
            stream_truncated=truncated,
            fallback_from=self.fallback_from,
        )

    def headers(self) -> dict[str, str]:
        h = {
            "x-request-id": self.request_id,
            "x-gateway-cache": self.cache_label,
            "x-gateway-cache-mode": self.cache_mode,
            "x-gateway-backend": self.backend,
            "x-gateway-upstream-calls": str(self.upstream_calls),
            "cache-control": "no-store" if self.cache_label != "hit" else "private, max-age=0",
            **self.rate_headers,
        }
        # In a shared (global-scope) cache, similarity and the miss reason are a
        # side channel: one tenant can probe what another asked by watching the
        # score and the reason. Publish neither for a global cache. Timing still
        # leaks; tenant scope is the only complete fix.
        if self.cache_scope == "tenant":
            if self.cache_result.similarity is not None:
                h["x-gateway-cache-similarity"] = f"{self.cache_result.similarity:.4f}"
            if self.cache_result.reason:
                h["x-gateway-cache-reason"] = self.cache_result.reason
        return h


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        cache: SemanticCache,
        router: Router,
        limiter: RateLimiter,
        flight: MemoryFlight | RedisFlight,
        metrics: GatewayMetrics,
        stats: Stats,
        hosted: HostedBudget | None = None,
        writer: CacheWriter | None = None,
    ) -> None:
        self.settings = settings
        self.cache = cache
        self.router = router
        self.limiter = limiter
        self.flight = flight
        self.metrics = metrics
        self.stats = stats
        self.hosted = hosted or HostedBudget()
        self.writer = writer or CacheWriter(cache)
        self._cleanup_tasks: set[asyncio.Task] = set()

    async def open(
        self,
        req: ChatCompletionRequest,
        tenant: TenantContext,
        request_id: str,
        *,
        t0: float | None = None,
        bypass_cache: bool = False,
        cache_mode: str | None = None,
        loop_check: bool = True,
    ) -> Opened:
        started = t0 if t0 is not None else time.perf_counter()
        # A deployment-level exact mode cannot be upgraded by a request header;
        # a request can only downgrade semantic lookup to exact.
        effective_mode = (
            "exact" if self.settings.cache_mode == "exact" or cache_mode == "exact" else "semantic"
        )
        prompt_text = conversation_text(req.messages) or req.last_user_text().strip()
        prompt_tokens = estimate_prompt_tokens(req)

        decision = await self.limiter.check(tenant, prompt_tokens)
        if not decision.allowed:
            raise GatewayError(
                429,
                f"rate limit exceeded: {decision.dimension} per minute for tenant "
                f"{tenant.tenant!r}; retry in {max(1, round(decision.retry_after_s))}s",
                code="rate_limit_exceeded",
                type="rate_limit_error",
                headers=decision.headers(),
            )

        namespace = self.cache.namespace(
            req.model, tenant.tenant, system_fingerprint(req.messages, req.tools)
        )
        eligible, reason = self._cache_eligible(req, prompt_text, bypass_cache)

        result = LookupResult("bypass", reason=reason)
        if reason == "disabled":
            result = LookupResult("disabled", reason=reason)
        entry: CacheEntry | None = None
        handle: StreamHandle | None = None
        ticket = None
        cache_generation: CacheGeneration | None = None

        if eligible:
            # Capture the epoch before doing anything that can outlive a flush.
            # A request that started before a flush must never write after it.
            try:
                cache_generation = await self.cache.generation(namespace)
            except Exception as exc:
                log.warning("cache generation read failed: %s", exc)
                self.stats.incr("cache_errors")
            # Exact and alias lookups are cheap Redis reads and are never
            # subject to the budget: a timeout there would abandon a guaranteed
            # hit. Only the embedding path is bounded.
            lookup = await self.cache.lookup_exact(namespace, prompt_text)
            skipped = False
            if lookup is None and effective_mode == "exact":
                # Exact-only control: do not embed, and do not join a vector
                # flight (there is no vector to recheck). The miss is stored in
                # the background exactly like a semantic-arm miss.
                self.stats.incr("cache_semantic_disabled")
                lookup = LookupResult("miss", reason="semantic_disabled")
            elif lookup is None:
                budget_s = self.settings.cache_lookup_budget_ms / 1000.0
                try:
                    async with asyncio.timeout(budget_s):
                        lookup = await self.cache.lookup_semantic(namespace, prompt_text)
                except TimeoutError:
                    # No vector, so this cannot be stored on the request path.
                    # It is recorded as a miss and written in the background.
                    self.stats.incr("cache_lookup_budget_exceeded")
                    self.metrics.cache_lookup_budget.inc()
                    lookup = LookupResult("miss", reason="lookup_budget")
                    skipped = True
            if lookup.hit:
                result, entry = lookup, lookup.entry
                if lookup.reason not in {"exact", "alias"}:
                    await self._remember_alias(
                        namespace,
                        prompt_text,
                        entry,
                        lookup.similarity,
                        generation=cache_generation,
                    )
            elif lookup.result == "error" and lookup.reason == "embedding_error":
                # The embedder failed but the store works: answer as a miss and
                # keep the exact cache warm (stored without a vector at the end).
                # No flight: there is no vector to recheck with.
                result = LookupResult("miss", reason="embedding_error")
            elif lookup.result == "error":
                result = LookupResult("bypass", reason="cache_error")
            elif skipped or effective_mode == "exact":
                # Do not join a flight: there is no vector to recheck with, and
                # waiting would turn a bounded skip (or an exact-only miss) into
                # a long queue.
                result = lookup
            else:
                result = lookup
                ticket = await self._join(namespace, prompt_text, lookup)
                if ticket.entry is not None:
                    entry = ticket.entry
                    # A coalesced hit is the leader's semantic result: this
                    # request embedded, missed, and joined a flight that then
                    # found an entry. Record the reason so the header and the
                    # benchmark's per-request accounting never see a hit with
                    # no provenance.
                    result = LookupResult(
                        "hit",
                        entry=entry,
                        similarity=lookup.similarity,
                        nearest_id=lookup.nearest_id,
                        vector=lookup.vector,
                        reason="semantic",
                    )
                    self.stats.flight["coalesced"] += 1
                    self.metrics.singleflight.labels(result="coalesced").inc()
                elif ticket.timed_out:
                    self.stats.flight["timeout"] += 1
                    self.metrics.singleflight.labels(result="timeout").inc()
                else:
                    self.stats.flight["leader"] += 1
                    self.metrics.singleflight.labels(result="leader").inc()

        if entry is None and handle is None:
            # Reserve atomically, then ask the router to exclude paid backends
            # if the tenant is over its ceiling. A tenant at the cap still gets
            # a free local backend instead of a blanket rejection.
            cap = tenant.hosted_calls_per_min
            reserved = False
            allow_hosted = True
            if cap:
                reserved = await self.hosted.reserve(tenant.tenant, cap)
                allow_hosted = reserved
                if not reserved:
                    self.metrics.hosted_cap_rejections.labels(tenant=tenant.tenant).inc()
            try:
                handle = await self.router.open(req, req.model, allow_hosted=allow_hosted)
                handle.loop_check = loop_check
                handle.request_id = request_id
                if hasattr(self.router, "note_open"):
                    self.router.note_open(tenant.tenant)
                if reserved and not getattr(handle, "hosted", False):
                    # A free backend served it, so give the paid slot back.
                    await self.hosted.refund(tenant.tenant)
            except NoBackendAvailable:
                if reserved:
                    await self.hosted.refund(tenant.tenant)
                if ticket is not None:
                    await self.flight.release(ticket)
                if cap and not reserved:
                    raise GatewayError(
                        429,
                        f"hosted spend cap reached for tenant {tenant.tenant!r}: "
                        f"{cap} paid calls/minute and no local backend is available",
                        code="hosted_cap_exceeded",
                        type="rate_limit_error",
                        headers={"retry-after": "60"},
                    ) from None
                raise
            except BaseException:
                # Also on cancellation (the client left while queued): give
                # back the paid-call reservation and the single-flight lead.
                if reserved:
                    await self.hosted.refund(tenant.tenant)
                if ticket is not None:
                    await self.flight.release(ticket)
                raise

        ttft_ms = (time.perf_counter() - started) * 1000
        opened = Opened(
            request_id=request_id,
            req=req,
            tenant=tenant,
            created=int(time.time()),
            t0=started,
            prompt_text=prompt_text,
            prompt_tokens=prompt_tokens,
            namespace=namespace,
            cache_result=result,
            entry=entry,
            handle=handle,
            ticket=ticket,
            ttft_ms=ttft_ms,
            fallback_from=list(getattr(handle, "fallback_from", []) or []),
            rate_headers=decision.headers(),
            cache_scope=self.settings.cache_scope,
            cache_mode=effective_mode,
            cache_generation=cache_generation,
        )
        return opened

    def _cache_eligible(
        self, req: ChatCompletionRequest, prompt_text: str, bypass_cache: bool
    ) -> tuple[bool, str]:
        if not self.settings.cache_enabled:
            return False, "disabled"
        if bypass_cache:
            return False, "bypass_header"
        if len(prompt_text) < self.settings.cache_min_chars:
            return False, "prompt_too_short"
        if self.settings.cache_single_turn_only and not is_single_turn(req.messages):
            return False, "multi_turn"
        ok, why = req.cacheable(self.settings.cache_max_temperature)
        return (True, "") if ok else (False, why)

    async def _remember_alias(
        self,
        namespace: str,
        text: str,
        entry: CacheEntry | None,
        similarity: float | None = None,
        *,
        generation: CacheGeneration | None = None,
    ) -> None:
        if entry is None:
            return
        self.stats.incr("cache_alias_attempts")
        await self.cache.store_alias(
            namespace,
            text,
            entry,
            similarity=similarity,
            generation=generation,
        )

    async def _join(self, namespace: str, text: str, lookup: LookupResult):
        vector = lookup.vector
        threshold = self.settings.cache_threshold
        window = self.settings.singleflight_window
        if (
            lookup.nearest_id
            and lookup.similarity is not None
            and lookup.similarity >= threshold - window
        ):
            key = f"{namespace}:near:{lookup.nearest_id}"
        else:
            key = f"{namespace}:text:{flight_hash(text)}"

        async def recheck():
            if vector is None:
                return None
            again = await self.cache.lookup_vector(namespace, text, vector)
            return again.entry

        return await self.flight.join(key, self.settings.singleflight_timeout_s, recheck)

    async def _iter(self, opened: Opened) -> AsyncIterator[UpstreamEvent]:
        if opened.entry is not None:
            text = opened.entry.response
            step = max(8, self.settings.cache_replay_chunk_chars)
            for i in range(0, len(text), step):
                chunk = text[i : i + step]
                yield UpstreamEvent(delta={"content": chunk}, content=chunk)
            yield UpstreamEvent(
                delta={},
                finish_reason=opened.entry.finish_reason or "stop",
                usage=Usage.make(opened.entry.prompt_tokens, opened.entry.completion_tokens),
                raw={"gateway": "cache_replay"},
            )
            return

        assert opened.handle is not None
        try:
            async for event in opened.handle.events():
                yield event
            await opened.handle.success()
        except UpstreamError as exc:
            await opened.handle.failure(exc.kind)
            raise
        except asyncio.CancelledError:
            await opened.handle.failure("client_disconnect", count_breaker=False)
            raise
        except Exception as exc:
            await opened.handle.failure("internal")
            raise UpstreamError(f"stream failed: {exc}", kind="internal") from exc

    async def sse(self, opened: Opened) -> AsyncIterator[bytes]:
        include_usage = bool(opened.req.stream_options and opened.req.stream_options.include_usage)
        content: list[str] = []
        usage: Usage | None = None
        finish_reason: str | None = None
        first = True
        error: UpstreamError | None = None
        completed = False

        try:
            async for event in self._iter(opened):
                if event.content:
                    content.append(event.content)
                if event.usage:
                    usage = event.usage
                if event.finish_reason:
                    finish_reason = event.finish_reason
                if not (event.content or event.delta or event.finish_reason):
                    continue
                delta = dict(event.delta)
                if first:
                    delta.setdefault("role", "assistant")
                    first = False
                chunk: dict[str, Any] = {
                    "id": f"chatcmpl-{opened.request_id[:20]}",
                    "object": "chat.completion.chunk",
                    "created": opened.created,
                    "model": opened.req.model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": delta,
                            "finish_reason": event.finish_reason,
                        }
                    ],
                }
                if event.usage:
                    chunk["usage"] = event.usage.model_dump()
                yield _sse(chunk)

            usage = self._usage(opened, content, usage)
            finish_chunk: dict[str, Any] = {
                "id": f"chatcmpl-{opened.request_id[:20]}",
                "object": "chat.completion.chunk",
                "created": opened.created,
                "model": opened.req.model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason or "stop"}],
            }
            if not include_usage:
                finish_chunk["gateway"] = opened.meta(
                    usage, (time.perf_counter() - opened.t0) * 1000
                ).model_dump()
            yield _sse(finish_chunk)
            if include_usage:
                yield _sse(
                    {
                        "id": f"chatcmpl-{opened.request_id[:20]}",
                        "object": "chat.completion.chunk",
                        "created": opened.created,
                        "model": opened.req.model,
                        "choices": [],
                        "usage": usage.model_dump(),
                        "gateway": opened.meta(
                            usage, (time.perf_counter() - opened.t0) * 1000
                        ).model_dump(),
                    }
                )
            # Commit the cache entry and account for usage *before* [DONE].
            # Clients often close the socket as soon as they see the sentinel,
            # which cancels this generator; a post-sentinel write would be lost.
            await self._finalize(
                opened,
                content="".join(content),
                usage=usage,
                finish_reason=finish_reason,
                error=None,
                stream=True,
                status=200,
            )
            completed = True
            yield b"data: [DONE]\n\n"
        except UpstreamError as exc:
            error = exc
            self.metrics.truncations.labels(reason=exc.kind).inc()
            payload = {
                "error": {
                    "message": exc.message,
                    "type": "upstream_error",
                    "code": f"stream_{exc.kind}",
                },
                "gateway": opened.meta(
                    self._usage(opened, content, usage),
                    (time.perf_counter() - opened.t0) * 1000,
                    truncated=True,
                ).model_dump(),
            }
            yield b"event: error\ndata: " + jsonutil.dumps(payload) + b"\n\n"
            await self._finalize(
                opened,
                content="".join(content),
                usage=self._usage(opened, content, usage),
                finish_reason=finish_reason,
                error=error,
                stream=True,
                status=502,
            )
            completed = True
            yield b"data: [DONE]\n\n"
        finally:
            if not completed:
                # Client disconnected mid-stream. The task may already be
                # cancelled, so shield the cleanup and let it finish in the
                # background if the await is interrupted.
                task = asyncio.create_task(
                    self._finalize(
                        opened,
                        content="".join(content),
                        usage=self._usage(opened, content, usage),
                        finish_reason=finish_reason,
                        error=UpstreamError(
                            "client disconnected before completion",
                            kind="client_disconnect",
                        ),
                        stream=True,
                        status=499,
                    )
                )
                self._cleanup_tasks.add(task)
                task.add_done_callback(self._cleanup_tasks.discard)
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    pass

    async def collect(self, opened: Opened) -> ChatCompletionResponse:
        content: list[str] = []
        usage: Usage | None = None
        finish_reason: str | None = None
        error: UpstreamError | None = None
        truncated = False
        try:
            for attempt in range(2):
                content, usage, finish_reason, error, truncated = [], None, None, None, False
                try:
                    async for event in self._iter(opened):
                        if event.content:
                            content.append(event.content)
                        if event.usage:
                            usage = event.usage
                        if event.finish_reason:
                            finish_reason = event.finish_reason
                except UpstreamError as exc:
                    error = exc
                    truncated = True
                    self.metrics.truncations.labels(reason=exc.kind).inc()
                if not (
                    attempt == 0 and error is not None and await self._loop_retry(opened, error)
                ):
                    break
        except asyncio.CancelledError:
            await self._finalize(
                opened,
                content="".join(content),
                usage=self._usage(opened, content, usage),
                finish_reason=finish_reason,
                error=UpstreamError("client disconnected", kind="client_disconnect"),
                stream=False,
                status=499,
            )
            raise

        text = "".join(content)
        final_usage = self._usage(opened, content, usage)
        await self._finalize(
            opened,
            content=text,
            usage=final_usage,
            finish_reason=finish_reason,
            error=error,
            stream=False,
            status=200 if error is None else 502,
        )
        if error is not None and not text:
            raise GatewayError(
                502,
                f"upstream failed before first token: {error.message}",
                code=f"upstream_{error.kind}",
                type="upstream_error",
            )
        return ChatCompletionResponse(
            id=f"chatcmpl-{opened.request_id[:20]}",
            created=opened.created,
            model=opened.req.model,
            choices=[
                Choice(
                    index=0,
                    message={"role": "assistant", "content": text},
                    finish_reason="error" if error else (finish_reason or "stop"),
                )
            ],
            usage=final_usage,
            gateway=opened.meta(
                final_usage, (time.perf_counter() - opened.t0) * 1000, truncated=truncated
            ),
        )

    async def _loop_retry(self, opened: Opened, error: UpstreamError) -> bool:
        """Not streamed, so nothing was sent yet: after a repetition loop, ask
        once more. The router has remembered the prompt and samples it.
        Within the router's loop-retry budget.
        Never on a paid backend (that would spend twice)."""
        old = opened.handle
        if (
            error.kind != "repeat_limit"
            or not self.settings.loop_retry
            or old is None
            or getattr(old, "hosted", False)
        ):
            return False
        allowed = getattr(self.router, "loop_retry_allowed", None)
        if allowed is not None and not allowed(opened.tenant.tenant):
            self.metrics.repeat_loops.labels(backend=old.backend, outcome="over_budget").inc()
            return False
        await old.aclose()
        opened.loop_retries += 1
        try:
            new = await self.router.open(opened.req, opened.req.model, allow_hosted=False)
        except (NoBackendAvailable, UpstreamError):
            self.metrics.repeat_loops.labels(backend=old.backend, outcome="retried_failed").inc()
            return False
        new.loop_check = old.loop_check
        new.request_id = old.request_id
        opened.handle = new
        self.metrics.repeat_loops.labels(backend=new.backend, outcome="retried").inc()
        return True

    def _usage(self, opened: Opened, content: list[str], usage: Usage | None) -> Usage:
        completion = (
            usage.completion_tokens
            if usage and usage.completion_tokens
            else estimate_tokens("".join(content))
        )
        prompt = usage.prompt_tokens if usage and usage.prompt_tokens else opened.prompt_tokens
        return Usage.make(prompt, completion)

    def _observe_cost(self, opened: Opened, usage: Usage) -> None:
        """Optional $ accounting. Unpriced models contribute zero, not a guess."""
        price = self.settings.model_pricing.get(opened.req.model)
        if not price:
            return
        in_rate = float(price.get("input_per_mtok", 0) or 0)
        out_rate = float(price.get("output_per_mtok", 0) or 0)
        labels = {"tenant": opened.tenant.tenant, "model": opened.req.model}
        if in_rate:
            self.metrics.cost_usd.labels(direction="input", **labels).inc(
                usage.prompt_tokens / 1_000_000 * in_rate
            )
        if out_rate:
            self.metrics.cost_usd.labels(direction="output", **labels).inc(
                usage.completion_tokens / 1_000_000 * out_rate
            )
        usd = usage.prompt_tokens / 1e6 * in_rate + usage.completion_tokens / 1e6 * out_rate
        if usd:
            self.stats.add_cost(usd)

    async def _finalize(
        self,
        opened: Opened,
        *,
        content: str,
        usage: Usage,
        finish_reason: str | None,
        error: UpstreamError | None,
        stream: bool,
        status: int,
    ) -> None:
        if opened.finalized:
            return
        opened.finalized = True

        if opened.handle is not None:
            await opened.handle.aclose()

        stored = False
        try:
            if (
                error is None
                and opened.cache_result.result == "miss"
                and opened.handle is not None
                and content
                and finish_reason in {"stop", None}
            ):
                job: dict[str, Any] = dict(
                    namespace=opened.namespace,
                    text=opened.prompt_text,
                    response=content,
                    finish_reason=finish_reason or "stop",
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    backend=opened.backend,
                    model=opened.req.model,
                )
                if opened.cache_result.vector is not None:
                    stored = await self.cache.store(
                        **job,
                        vector=opened.cache_result.vector,
                        generation=opened.cache_generation,
                    )
                elif opened.cache_result.reason == "embedding_error":
                    # The embedder just failed: do not queue more work for it.
                    stored = await self.cache.store(
                        **job, generation=opened.cache_generation, exact_only=True
                    )
                else:
                    # Lookup was skipped by the budget (or semantic lookup is
                    # disabled): no vector yet. Compute it off the request path
                    # so the cache still warms, instead of never storing.
                    stored = await self.writer.enqueue(**job, generation=opened.cache_generation)
                    if not stored:
                        # The write queue is full, so the embedder is behind.
                        # Keep at least the exact entry: it costs no embedding.
                        stored = await self.cache.store(
                            **job, generation=opened.cache_generation, exact_only=True
                        )
        finally:
            # A cache write must never strand single-flight waiters.
            if opened.ticket is not None and opened.ticket.leader:
                await self.flight.release(opened.ticket)

        if opened.entry is None and usage.completion_tokens > 0:
            await self.limiter.settle(opened.tenant, usage.completion_tokens)

        cache_bucket = "hit" if opened.entry is not None else "miss"
        if opened.ttft_ms is not None:
            self.metrics.observe_ttft(cache_bucket, opened.backend, opened.ttft_ms / 1000)
            self.stats.record_ttft(cache_bucket, opened.ttft_ms / 1000)
        self.metrics.observe_e2e(cache_bucket, stream, time.perf_counter() - opened.t0)
        self.metrics.tokens.labels(direction="prompt").inc(usage.prompt_tokens)
        self.metrics.tokens.labels(direction="completion").inc(usage.completion_tokens)
        self._observe_cost(opened, usage)
        self.metrics.requests.labels(
            tenant=opened.tenant.tenant,
            status=str(status),
            stream=str(stream).lower(),
        ).inc()

        record = RequestRecord(
            request_id=opened.request_id,
            tenant=opened.tenant.tenant,
            model=opened.req.model,
            cache=opened.cache_label,
            backend=opened.backend,
            ttft_ms=opened.ttft_ms,
            total_ms=(time.perf_counter() - opened.t0) * 1000,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            status=status,
            error=f"{error.kind}: {error.message}" if error else None,
            similarity=opened.cache_result.similarity,
        )
        self.stats.record_request(record)

        log.info(
            "request complete",
            extra={
                "request_id": opened.request_id,
                "tenant": opened.tenant.tenant,
                "model": opened.req.model,
                "cache": opened.cache_label,
                "cache_similarity": opened.cache_result.similarity,
                "backend": opened.backend,
                "ttft_ms": round(opened.ttft_ms or 0, 1),
                "total_ms": round(record.total_ms, 1),
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "upstream_calls": opened.upstream_calls,
                "stored": stored,
                "status": status,
                "truncated": bool(error),
                "error": error.kind if error else None,
            },
        )


def estimate_prompt_tokens(req: ChatCompletionRequest) -> int:
    total = 3
    for msg in req.messages:
        total += estimate_tokens(msg.text()) + 4
    if req.tools:
        total += estimate_tokens(jsonutil.dumps_stable(req.tools).decode())
    return total


def _sse(payload: dict[str, Any]) -> bytes:
    return b"data: " + jsonutil.dumps(payload) + b"\n\n"
