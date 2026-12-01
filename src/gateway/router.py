from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from .circuit import CircuitBreaker, CircuitState
from .config import BackendConfig, Settings
from .errors import NoBackendAvailable, UpstreamError
from .metrics import GatewayMetrics
from .schemas import ChatCompletionRequest
from .upstream.base import Adapter, UpstreamEvent
from .upstream.ollama import OllamaAdapter
from .upstream.openai import OpenAIAdapter

log = logging.getLogger("gateway.router")


class Admission:
    """Per-backend concurrency gate.

    `spill` rejects immediately so the router can try the next backend;
    `queue` waits, bounded by a timeout. This is how we avoid paying hosted
    API prices for traffic a local GPU could have absorbed.
    """

    def __init__(self, limit: int, mode: str = "spill") -> None:
        self.limit = max(0, limit)
        self.mode = mode
        self.active = 0
        self._cond = asyncio.Condition()

    async def try_acquire(self) -> bool:
        if self.limit == 0:
            self.active += 1
            return True
        async with self._cond:
            if self.active >= self.limit:
                return False
            self.active += 1
            return True

    async def acquire(self, timeout_s: float) -> float | None:
        """Return queue-wait seconds, or None on timeout."""
        if self.limit == 0:
            self.active += 1
            return 0.0
        started = time.perf_counter()
        async with self._cond:
            while self.active >= self.limit:
                remaining = timeout_s - (time.perf_counter() - started)
                if remaining <= 0:
                    return None
                try:
                    await asyncio.wait_for(self._cond.wait(), remaining)
                except TimeoutError:
                    return None
            self.active += 1
            return time.perf_counter() - started

    async def release(self) -> None:
        async with self._cond:
            if self.active > 0:
                self.active -= 1
            self._cond.notify()


@dataclass
class BackendRuntime:
    cfg: BackendConfig
    adapter: Adapter
    breaker: CircuitBreaker
    admission: Admission
    healthy: bool = True
    last_health_check: float = 0.0
    stats: dict[str, int] = field(default_factory=dict)


class StreamHandle:
    """One committed upstream stream.

    Once `open()` returns, an HTTP 200 is effectively committed (headers are
    about to be sent). Failures from here on cannot be retried; they must be
    surfaced in-band.
    """

    def __init__(
        self,
        runtime: BackendRuntime,
        permit: str | None,
        gen: AsyncIterator[UpstreamEvent],
        first: UpstreamEvent,
        router: Router,
        queue_wait_s: float = 0.0,
    ) -> None:
        self.runtime = runtime
        self.permit = permit
        self._gen = gen
        self._first = first
        self._router = router
        self.queue_wait_s = queue_wait_s
        self._finalized = False
        self._released = False
        self.backend = runtime.cfg.name
        self.hosted = bool(runtime.cfg.hosted)
        self.first = first
        self.fallback_from: list[str] = []

    async def events(self) -> AsyncIterator[UpstreamEvent]:
        yield self._first
        async for event in self._gen:
            yield event

    async def success(self) -> None:
        if self._finalized:
            return
        self._finalized = True
        self.runtime.breaker.on_success(self.permit)
        self.runtime.stats["success"] = self.runtime.stats.get("success", 0) + 1
        self._router.metrics.upstream_requests.labels(
            backend=self.backend, outcome="success"
        ).inc()

    async def failure(self, kind: str, *, count_breaker: bool = True) -> None:
        if self._finalized:
            return
        self._finalized = True
        if count_breaker:
            self.runtime.breaker.on_failure(self.permit)
        else:
            self.runtime.breaker.release(self.permit)
        self.runtime.stats["errors"] = self.runtime.stats.get("errors", 0) + 1
        self._router.metrics.upstream_errors.labels(backend=self.backend, kind=kind).inc()
        self._router.metrics.upstream_requests.labels(
            backend=self.backend, outcome="error"
        ).inc()

    async def aclose(self) -> None:
        try:
            await self._gen.aclose()
        except Exception:
            pass
        if not self._finalized:
            # Consumer went away (client disconnect) or never finished.
            self.runtime.breaker.release(self.permit)
            self._finalized = True
        if not self._released:
            self._released = True
            await self.runtime.admission.release()
            self._router.dec_inflight(self.backend)


class Router:
    def __init__(self, settings: Settings, metrics: GatewayMetrics) -> None:
        self.settings = settings
        self.metrics = metrics
        self.runtimes: list[BackendRuntime] = []
        self.admission_timeout_s = 30.0
        self._health_task: asyncio.Task | None = None
        for cfg in settings.backends:
            if not cfg.enabled:
                continue
            adapter: Adapter = (
                OllamaAdapter(cfg) if cfg.kind == "ollama" else OpenAIAdapter(cfg)
            )
            breaker = CircuitBreaker(
                cfg.name, on_state=self._on_circuit_state
            )
            self.runtimes.append(
                BackendRuntime(
                    cfg=cfg,
                    adapter=adapter,
                    breaker=breaker,
                    admission=Admission(cfg.max_concurrency, cfg.admission),
                )
            )

    def _on_circuit_state(self, name: str, state: str) -> None:
        self.metrics.circuit_open.labels(backend=name).set(
            1 if state in {CircuitState.OPEN.value, CircuitState.HALF_OPEN.value} else 0
        )

    def dec_inflight(self, name: str) -> None:
        self.metrics.backend_inflight.labels(backend=name).dec()

    def candidates(self, model: str, *, allow_hosted: bool = True) -> list[BackendRuntime]:
        out = [
            rt
            for rt in self.runtimes
            if rt.cfg.supports(model) and (allow_hosted or not rt.cfg.hosted)
        ]
        out.sort(
            key=lambda rt: (
                0 if rt.healthy else 1,
                rt.cfg.priority,
                (rt.admission.active / rt.cfg.max_concurrency)
                if rt.cfg.max_concurrency
                else 0.0,
            )
        )
        return out

    async def open(
        self, req: ChatCompletionRequest, model: str, *, allow_hosted: bool = True
    ) -> StreamHandle:
        cands = self.candidates(model, allow_hosted=allow_hosted)
        if not cands:
            raise NoBackendAvailable(model, "no configured backend serves this model")

        errors: list[str] = []
        # Phase 1: prefer a backend with a free slot (spill, never wait).
        for rt in cands:
            permit = rt.breaker.acquire()
            if permit is None:
                continue
            if not await rt.admission.try_acquire():
                rt.breaker.release(permit)
                continue
            try:
                handle = await self._open_one(rt, req, model, permit, 0.0)
                handle.fallback_from = list(errors)
                return handle
            except UpstreamError as exc:
                errors.append(f"{rt.cfg.name}:{exc.kind}")
                await self._failed(rt, permit, exc)
                continue

        # Phase 2: everything is busy or unhealthy. Queue on the best
        # remaining backend instead of failing the request outright.
        for rt in cands:
            permit = rt.breaker.acquire()
            if permit is None:
                continue
            waited = await rt.admission.acquire(self.admission_timeout_s)
            if waited is None:
                rt.breaker.release(permit)
                continue
            try:
                handle = await self._open_one(rt, req, model, permit, waited)
                handle.fallback_from = list(errors)
                return handle
            except UpstreamError as exc:
                errors.append(f"{rt.cfg.name}:{exc.kind}")
                await self._failed(rt, permit, exc)
                continue

        detail = ", ".join(errors[-4:]) or "all circuits open or saturated"
        raise NoBackendAvailable(model, detail)

    async def _failed(self, rt: BackendRuntime, permit: str | None, exc: UpstreamError) -> None:
        rt.breaker.on_failure(permit)
        await rt.admission.release()
        self.metrics.upstream_errors.labels(backend=rt.cfg.name, kind=exc.kind).inc()
        self.metrics.upstream_requests.labels(backend=rt.cfg.name, outcome="error").inc()
        log.warning("backend %s failed: %s (%s)", rt.cfg.name, exc.message, exc.kind)

    async def _open_one(
        self,
        rt: BackendRuntime,
        req: ChatCompletionRequest,
        model: str,
        permit: str | None,
        queue_wait_s: float,
    ) -> StreamHandle:
        upstream_model = rt.cfg.upstream_model(model)
        if not upstream_model:
            await rt.admission.release()
            rt.breaker.release(permit)
            raise NoBackendAvailable(model, f"{rt.cfg.name} has no mapping")
        self.metrics.backend_inflight.labels(backend=rt.cfg.name).inc()
        self.metrics.upstream_requests.labels(backend=rt.cfg.name, outcome="attempt").inc()
        gen = rt.adapter.stream_chat(req, upstream_model)
        try:
            async with asyncio.timeout(rt.cfg.first_token_timeout_s):
                first = await self._first_meaningful(gen)
        except TimeoutError as exc:
            await gen.aclose()
            self.metrics.backend_inflight.labels(backend=rt.cfg.name).dec()
            raise UpstreamError(
                f"no first token within {rt.cfg.first_token_timeout_s:.0f}s",
                kind="ttft_timeout",
            ) from exc
        except StopAsyncIteration as exc:
            await gen.aclose()
            self.metrics.backend_inflight.labels(backend=rt.cfg.name).dec()
            raise UpstreamError("upstream produced no content", kind="empty_stream") from exc
        except UpstreamError:
            await gen.aclose()
            self.metrics.backend_inflight.labels(backend=rt.cfg.name).dec()
            raise
        except Exception as exc:
            await gen.aclose()
            self.metrics.backend_inflight.labels(backend=rt.cfg.name).dec()
            raise UpstreamError(f"unexpected upstream error: {exc}", kind="internal") from exc
        return StreamHandle(rt, permit, gen, first, self, queue_wait_s)

    @staticmethod
    async def _first_meaningful(gen: AsyncIterator[UpstreamEvent]) -> UpstreamEvent:
        while True:
            event = await gen.__anext__()
            if event.meaningful:
                return event

    async def check_health_once(self) -> None:
        async def check(rt: BackendRuntime) -> None:
            ok = await rt.adapter.health()
            rt.healthy = ok
            rt.last_health_check = time.time()
            self.metrics.backend_healthy.labels(backend=rt.cfg.name).set(1 if ok else 0)

        await asyncio.gather(*(check(rt) for rt in self.runtimes), return_exceptions=True)

    async def start_health_loop(self, interval_s: float = 5.0) -> None:
        await self.check_health_once()
        async def loop() -> None:
            while True:
                await asyncio.sleep(interval_s)
                await self.check_health_once()
        self._health_task = asyncio.create_task(loop(), name="backend-health")

    def snapshot(self) -> dict:
        return {
            rt.cfg.name: {
                "kind": rt.cfg.kind,
                "models": rt.cfg.models,
                "healthy": rt.healthy,
                "circuit": rt.breaker.snapshot(),
                "inflight": rt.admission.active,
                "max_concurrency": rt.cfg.max_concurrency,
                "stats": rt.stats,
            }
            for rt in self.runtimes
        }

    async def close(self) -> None:
        if self._health_task:
            self._health_task.cancel()
            try:
                await self._health_task
            except asyncio.CancelledError:
                pass
        for rt in self.runtimes:
            await rt.adapter.close()
