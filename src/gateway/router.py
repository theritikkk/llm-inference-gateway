from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator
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


class QueueFull(Exception):
    """The backend's wait queue is at `max_queue`; the request did not join it."""


class Admission:
    """Per-backend concurrency gate with an optional bounded FIFO wait queue.

    `spill` never waits: when every slot is busy the router moves on to the
    next backend at once. `queue` waits for a slot, up to a timeout, in a queue
    of at most `max_queue` requests (0 = unlimited).

    The queue is first-in, first-out with direct hand-off: a released slot is
    given to the oldest waiter, never left free for a newcomer to grab, and a
    newcomer only takes a free slot when nobody is waiting. Without the
    hand-off a request arriving at the right instant could overtake requests
    that had already waited seconds.

    Everything here runs on one event loop and never awaits between checking
    and changing state, so no lock is needed: the limit and the queue cap are
    exact even when a thousand requests arrive at once.
    """

    # Weight of the newest sample in the service-time average.
    EWMA_ALPHA = 0.2

    def __init__(self, limit: int, mode: str = "spill", max_queue: int = 0) -> None:
        self.limit = max(0, limit)
        self.mode = mode
        self.max_queue = max(0, max_queue)
        self.active = 0
        self._waiters: deque[asyncio.Future[None]] = deque()
        self.service_s: float | None = None

    @property
    def waiting(self) -> int:
        return len(self._waiters)

    @property
    def queues(self) -> bool:
        return self.mode == "queue" and self.limit > 0

    def queue_has_room(self) -> bool:
        return self.queues and (self.max_queue == 0 or len(self._waiters) < self.max_queue)

    def _take_free_slot(self) -> bool:
        if self.limit == 0:
            self.active += 1
            return True
        if self.active < self.limit and not self._waiters:
            self.active += 1
            return True
        return False

    async def try_acquire(self) -> bool:
        return self._take_free_slot()

    async def acquire(self, timeout_s: float) -> float | None:
        """Wait for a slot. Return the seconds waited, or None on timeout.

        Raise QueueFull, without waiting, when the queue is at `max_queue`.
        If the caller is cancelled while waiting it leaves the queue, and a
        slot that was handed to it at that instant goes to the next waiter.
        """
        if self._take_free_slot():
            return 0.0
        if self.max_queue and len(self._waiters) >= self.max_queue:
            raise QueueFull
        started = time.perf_counter()
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.append(fut)
        try:
            async with asyncio.timeout(max(0.0, timeout_s)):
                await asyncio.shield(fut)
        except TimeoutError:
            if fut.done() and not fut.cancelled():
                return time.perf_counter() - started  # handed over at the deadline
            self._leave(fut)
            return None
        except asyncio.CancelledError:
            if fut.done() and not fut.cancelled():
                self._release_now()  # it was ours: pass it on
            else:
                self._leave(fut)
            raise
        return time.perf_counter() - started

    def _leave(self, fut: asyncio.Future[None]) -> None:
        fut.cancel()
        try:
            self._waiters.remove(fut)
        except ValueError:
            pass

    def _release_now(self) -> None:
        while self._waiters:
            fut = self._waiters.popleft()
            if not fut.done():
                fut.set_result(None)  # the slot moves to this waiter
                return
        if self.active > 0:
            self.active -= 1

    async def release(self) -> None:
        self._release_now()

    def observe_service(self, seconds: float) -> None:
        """Record how long a request held a slot (for the wait estimate)."""
        if seconds <= 0:
            return
        if self.service_s is None:
            self.service_s = seconds
        else:
            self.service_s += self.EWMA_ALPHA * (seconds - self.service_s)

    def estimated_wait_s(self, fallback_service_s: float = 1.0) -> float:
        """Expected wait for a request joining the back of the queue now.

        With every slot busy and W requests waiting, a newcomer starts after
        W + 1 slots free up; `limit` slots each free up about once per mean
        service time, so the wait is about (W + 1) * service / limit.
        """
        if self.limit == 0:
            return 0.0
        service = self.service_s if self.service_s is not None else fallback_service_s
        if self.active < self.limit and not self._waiters:
            return 0.0
        return (len(self._waiters) + 1) * service / self.limit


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
        gen: AsyncGenerator[UpstreamEvent, None],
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
        self.slot_t0 = time.perf_counter()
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
        self._router.metrics.upstream_requests.labels(backend=self.backend, outcome="success").inc()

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
        self._router.metrics.upstream_requests.labels(backend=self.backend, outcome="error").inc()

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
            self.runtime.admission.observe_service(time.perf_counter() - self.slot_t0)
            await self.runtime.admission.release()
            self._router.dec_inflight(self.backend)


class Router:
    def __init__(self, settings: Settings, metrics: GatewayMetrics) -> None:
        self.settings = settings
        self.metrics = metrics
        self.runtimes: list[BackendRuntime] = []
        # Test hook: when set, overrides every backend's queue_timeout_s.
        self.admission_timeout_s: float | None = None
        self._health_task: asyncio.Task | None = None
        for cfg in settings.backends:
            if not cfg.enabled:
                continue
            adapter: Adapter = OllamaAdapter(cfg) if cfg.kind == "ollama" else OpenAIAdapter(cfg)
            breaker = CircuitBreaker(cfg.name, on_state=self._on_circuit_state)
            self.runtimes.append(
                BackendRuntime(
                    cfg=cfg,
                    adapter=adapter,
                    breaker=breaker,
                    admission=Admission(cfg.max_concurrency, cfg.admission, cfg.max_queue),
                )
            )
        self._watch_queues()

    def _watch_queues(self) -> None:
        # Read at scrape time, so the gauge is exact whatever changed the queue
        # (a hand-off, a timeout, a cancelled waiter).
        if not self.metrics.enabled:
            return
        for rt in self.runtimes:
            adm = rt.admission
            self.metrics.backend_queue_length.labels(backend=rt.cfg.name).set_function(
                lambda adm=adm: adm.waiting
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
                (rt.admission.active / rt.cfg.max_concurrency) if rt.cfg.max_concurrency else 0.0,
            )
        )
        return out

    async def open(
        self, req: ChatCompletionRequest, model: str, *, allow_hosted: bool = True
    ) -> StreamHandle:
        """Pick a backend and open a stream on it, before any byte is sent.

        Phase 1 takes a free slot on the best backend, never waiting. Phase 2
        joins the wait queue of one `queue`-mode backend: the one with the
        shortest expected wait whose queue has room. All waiting shares one
        deadline (the first chosen backend's `queue_timeout_s`), so a request
        never waits out one timeout per backend. When nothing can take the
        request, NoBackendAvailable carries the reason and a Retry-After
        estimated from the queue.
        """
        cands = self.candidates(model, allow_hosted=allow_hosted)
        if not cands:
            raise NoBackendAvailable(model, "no configured backend serves this model")

        errors: list[str] = []
        reasons: list[str] = []
        # Phase 1: a free slot anywhere, no waiting.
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

        # Phase 2: wait in one queue. The circuit permit is taken only once a
        # slot is ours, so a waiting request never holds a half-open probe.
        deadline: float | None = None
        tried: set[str] = set()
        while True:
            queueable = [
                rt
                for rt in cands
                if rt.cfg.name not in tried and rt.admission.queues and rt.breaker.available()
            ]
            if not queueable:
                break
            with_room = [rt for rt in queueable if rt.admission.queue_has_room()]
            for rt in queueable:
                if not rt.admission.queue_has_room():
                    tried.add(rt.cfg.name)
                    self._refuse(rt, "queue_full", reasons)
            if not with_room:
                break
            rt = min(with_room, key=lambda b: b.admission.estimated_wait_s())
            tried.add(rt.cfg.name)
            if deadline is None:
                timeout = (
                    self.admission_timeout_s
                    if self.admission_timeout_s is not None
                    else rt.cfg.queue_timeout_s
                )
                deadline = time.perf_counter() + timeout
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            name = rt.cfg.name
            started = time.perf_counter()
            try:
                waited = await rt.admission.acquire(remaining)
            except QueueFull:
                self._refuse(rt, "queue_full", reasons)
                continue
            except asyncio.CancelledError:
                self.metrics.backend_queue_wait.labels(backend=name, outcome="cancelled").observe(
                    time.perf_counter() - started
                )
                raise
            if waited is None:
                self.metrics.backend_queue_wait.labels(backend=name, outcome="timeout").observe(
                    time.perf_counter() - started
                )
                self._refuse(rt, "queue_timeout", reasons)
                break
            self.metrics.backend_queue_wait.labels(backend=name, outcome="admitted").observe(waited)
            permit = rt.breaker.acquire()
            if permit is None:
                # The circuit opened while we waited.
                await rt.admission.release()
                self._refuse(rt, "circuit_open", reasons)
                continue
            try:
                handle = await self._open_one(rt, req, model, permit, waited)
                handle.fallback_from = list(errors)
                return handle
            except UpstreamError as exc:
                errors.append(f"{rt.cfg.name}:{exc.kind}")
                await self._failed(rt, permit, exc)
                continue

        if not reasons:
            if all(not rt.breaker.available() for rt in cands):
                reasons.append("circuit_open")
            elif not errors:
                reasons.append("all_busy")  # every backend full and none queues
                for rt in cands:
                    if rt.breaker.available():
                        self.metrics.admission_refusals.labels(
                            backend=rt.cfg.name, reason="all_busy"
                        ).inc()
        detail = ", ".join(errors[-4:]) or "all circuits open or saturated"
        exc = NoBackendAvailable(model, detail)
        retry = self.retry_after_s(cands)
        if retry is not None:
            exc.headers["retry-after"] = str(retry)
        exc.headers["x-gateway-refusal"] = reasons[-1] if reasons else "upstream_error"
        raise exc

    def _refuse(self, rt: BackendRuntime, reason: str, reasons: list[str]) -> None:
        reasons.append(reason)
        self.metrics.admission_refusals.labels(backend=rt.cfg.name, reason=reason).inc()

    def retry_after_s(self, cands: list[BackendRuntime]) -> int | None:
        """Seconds a refused client should wait before trying again.

        The estimate is the shortest expected wait among the backends that can
        take the request once their queue drains (see Admission.estimated_wait_s),
        stretched by a random 0-25 % so that clients refused together do not
        all come back in the same second. A circuit that is open contributes
        its remaining cooldown instead. None when nothing is known.
        """
        best: float | None = None
        for rt in cands:
            if rt.breaker.available():
                est = rt.admission.estimated_wait_s(fallback_service_s=rt.cfg.queue_timeout_s / 10)
            else:
                est = rt.breaker.seconds_until_retry()
            if est is not None and (best is None or est < best):
                best = est
        if best is None:
            return None
        return max(1, math.ceil(best * random.uniform(1.0, 1.25)))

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
        slot_t0 = time.perf_counter()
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
        handle = StreamHandle(rt, permit, gen, first, self, queue_wait_s)
        handle.slot_t0 = slot_t0
        return handle

    @staticmethod
    async def _first_meaningful(gen: AsyncGenerator[UpstreamEvent, None]) -> UpstreamEvent:
        while True:
            event = await gen.__anext__()
            if event.meaningful:
                return event

    async def check_health_once(self) -> None:
        async def check(rt: BackendRuntime) -> None:
            ok = await rt.adapter.health()
            rt.healthy = ok
            rt.last_health_check = time.time()
            if ok:
                rt.breaker.on_health_ok()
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
