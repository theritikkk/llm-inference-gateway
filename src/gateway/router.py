from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import random
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .circuit import CircuitBreaker, CircuitState
from .config import BackendConfig, Settings
from .errors import NoBackendAvailable, UpstreamError
from .loops import Loop, LoopWatch
from .metrics import GatewayMetrics
from .schemas import ChatCompletionRequest
from .upstream.base import Adapter, UpstreamEvent
from .upstream.ollama import OllamaAdapter
from .upstream.openai import OpenAIAdapter

log = logging.getLogger("gateway.router")

# A backend that answers 429 or 503 is saying "busy", not "broken".
BUSY_STATUS = frozenset({429, 503})
# Pause before the one retry on the same slot after a busy answer. The usual
# cause is a slot freed in the gateway a moment before the backend frees its
# own (the previous client left mid-stream and the backend has not noticed).
BUSY_RETRY_S = 0.1


def is_blank(event: UpstreamEvent) -> bool:
    """An answer that ended normally with nothing in it: no text, no tool call."""
    return (
        event.finish_reason == "stop"
        and not event.content
        and not event.delta.get("content")
        and not event.delta.get("tool_calls")
    )


def nudged(req: ChatCompletionRequest) -> ChatCompletionRequest | None:
    """The same request with a line break after the last user message's text.

    Some chat templates (falcon3's in Ollama's library) put the assistant tag
    straight after the user's text with no line break; on some prompts the
    model then emits that tag, a stop word, as its first token and the answer
    is empty. A trailing line break avoids it and changes nothing else. None
    when the last message is not user text.
    """
    last = req.messages[-1]
    if last.role != "user":
        return None
    out = req.model_copy(deep=True)
    msg = out.messages[-1]
    if isinstance(msg.content, str):
        msg.content = msg.content + "\n"
        return out
    if isinstance(msg.content, list):
        for part in reversed(msg.content):
            if isinstance(part, dict) and part.get("type") == "text":
                part["text"] = str(part.get("text", "")) + "\n"
                return out
    return None


def with_loop_retry(req: ChatCompletionRequest, temperature: float) -> ChatCompletionRequest:
    """The same request sampled instead of greedy: temperature raised to at
    least `temperature`, with a fixed seed when the client gave none, so the
    retry is reproducible. A loop at temperature 0 repeats every time."""
    current = req.temperature or 0.0
    if current >= temperature:
        return req
    out = req.model_copy(deep=True)
    out.temperature = temperature
    if (out.model_extra or {}).get("seed") is None:
        setattr(out, "seed", 1)  # noqa: B010 (an extra field: not declared on the model)
    return out


def _blank_key(backend: str, upstream_model: str, req: ChatCompletionRequest) -> str:
    msgs = [m.model_dump(exclude_none=True) for m in req.messages]
    raw = json.dumps([backend, upstream_model, msgs], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def is_busy(exc: UpstreamError) -> bool:
    return exc.status_code in BUSY_STATUS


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

    def estimated_wait_s(
        self, fallback_service_s: float = 1.0, ages: Sequence[float] = ()
    ) -> float:
        """Expected wait for a request joining the back of the queue now.

        Each busy slot frees when its request finishes: after about
        service - age, where `ages` are how long the running requests have
        held their slots (a slot with no known age counts as just started).
        After that the slot serves one waiter per service time. With W
        requests waiting, the newcomer gets the slot that frees
        (W mod limit)-th soonest, on its (W div limit + 1)-th turn.

        With requests started at spread-out times this is about
        (W + 1) * service / limit. It differs when they started together, as
        in a burst: then all slots free at once, every service time, and a
        newcomer behind 100 waiters on 100 slots waits two service times,
        not one.
        """
        if self.limit == 0:
            return 0.0
        if self.active < self.limit and not self._waiters:
            return 0.0
        service = self.service_s if self.service_s is not None else fallback_service_s
        free = max(0, self.limit - self.active)
        known = sorted(ages, reverse=True)[: self.active]
        residual = sorted(
            [0.0] * free
            + [max(0.0, service - a) for a in known]
            + [service] * (self.limit - free - len(known))
        )
        k = len(self._waiters)
        return residual[k % self.limit] + (k // self.limit) * service


def _waiting_of(adm: Admission) -> Callable[[], float]:
    return lambda: adm.waiting


@dataclass
class BackendRuntime:
    cfg: BackendConfig
    adapter: Adapter
    breaker: CircuitBreaker
    admission: Admission
    healthy: bool = True
    last_health_check: float = 0.0
    stats: dict[str, int] = field(default_factory=dict)
    # Streams holding a slot now; their ages bound the service time from
    # below before any request has completed.
    running: set[StreamHandle] = field(default_factory=set)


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
        self._succeeded = False
        self._released = False
        self.backend = runtime.cfg.name
        self.hosted = bool(runtime.cfg.hosted)
        self.first = first
        self.fallback_from: list[str] = []
        self.blank_retries = 0
        self.memo_key = ""
        self.loop_penalised = False
        self.prompt_text = ""
        self.loop_level = 0
        self.request_id = ""
        self.upstream_model = ""
        self.temperature: float | None = None
        self.loop_check = True  # the pipeline turns it off for x-gateway-loop-check: 0
        self.loop_found: Loop | None = None
        runtime.running.add(self)

    async def events(self) -> AsyncIterator[UpstreamEvent]:
        s = self._router.settings
        watch = (
            LoopWatch(self.prompt_text, min_repeats=s.loop_min_repeats, min_span=s.loop_min_span)
            if s.loop_detect and self.loop_check
            else None
        )
        yield self._first
        if watch is not None:
            watch.feed(self._first.content or "")
        async for event in self._gen:
            yield event
            if watch is not None and event.content and watch.feed(event.content):
                # Stop generating: every further token would repeat the loop.
                self.loop_found = watch.found
                self._router.metrics.repeat_loops.labels(
                    backend=self.backend, outcome="detected"
                ).inc()
                try:
                    await self._gen.aclose()
                except Exception:
                    pass
                found = watch.found
                assert found is not None
                raise UpstreamError(
                    f"gateway: the answer repeats {found.unit.strip()[:40]!r} "
                    f"{found.repeats} times; stopped as a repetition loop",
                    kind="repeat_limit",
                )

    async def success(self) -> None:
        if self._finalized:
            return
        self._finalized = True
        self._succeeded = True
        self._router.loop_health(self.backend, self.upstream_model, looped=False)
        self.runtime.breaker.on_success(self.permit)
        self.runtime.stats["success"] = self.runtime.stats.get("success", 0) + 1
        self._router.metrics.upstream_requests.labels(backend=self.backend, outcome="success").inc()

    async def failure(self, kind: str, *, count_breaker: bool = True) -> None:
        if self._finalized:
            return
        self._finalized = True
        if kind == "repeat_limit":
            # The model looped; the backend is fine.
            count_breaker = False
            outcome = "penalised_again" if self.loop_penalised else "aborted"
            self._router.metrics.repeat_loops.labels(backend=self.backend, outcome=outcome).inc()
            self._router.remember_loop(self.backend, self.memo_key)
            self._router.loop_health(self.backend, self.upstream_model, looped=True)
            # One line per loop, to find out later what makes them happen
            # (model, backend, sampling, load, time of day, which prompt). No
            # text: the prompt and the repeated piece are logged as keyed
            # hashes (equal text -> equal hash, but the text cannot be read
            # back or guessed offline), plus the request id to find the request.
            found = self.loop_found
            fp = self._router.fingerprint
            log.warning(
                "repetition loop: request_id=%s backend=%s model=%s found_by=%s "
                "temperature=%s level=%s in_flight=%s unit_hash=%s unit_len=%s "
                "repeats=%s prompt_hash=%s",
                self.request_id,
                self.backend,
                self.upstream_model,
                "gateway" if found else "backend",
                self.temperature,
                self.loop_level,
                len(self.runtime.running),
                fp(found.unit) if found else None,
                len(found.unit) if found else None,
                found.repeats if found else None,
                fp(self.memo_key),
            )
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
            self.runtime.running.discard(self)
            if self._succeeded:
                # Only a request that ran to the end says how long requests
                # take. One cut short by its client says how long the client
                # waited; learning from those under overload (when clients
                # give up the most) makes requests look short, the waits look
                # short, and the gateway admit more requests that will be
                # given up on.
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
        # Prompts that came back blank on a backend and needed the changed
        # form: sent in that form at once next time (bounded, oldest out).
        self._blank_memo: OrderedDict[str, None] = OrderedDict()
        # Prompts whose answer a backend aborted in a repetition loop: sampled at
        # a higher temperature from then on (bounded, oldest out).
        # prompt key -> how many times it looped (picks the retry temperature)
        # (expires after loop_memo_ttl_s, so a prompt is not sampled forever)
        self._loop_memo: OrderedDict[str, tuple[int, float]] = OrderedDict()
        key = settings.log_hash_key
        self._hash_key = key.encode() if key else secrets.token_bytes(32)
        # per (backend, model): the last loop_health_window answers, looped or not
        self._loop_samples: dict[tuple[str, str], deque[bool]] = {}
        self.loop_store: Any = None  # a redis.asyncio client, set by the app
        self._shared_hash_key: bytes | None = None
        self._store_tasks: set[asyncio.Future[None]] = set()
        # Markers that could not be written to Redis, re-sent once it answers
        # again (an in-process outbox; bounded, oldest dropped).
        self._loop_outbox: OrderedDict[str, int] = OrderedDict()
        self._loop_degraded: set[tuple[str, str]] = set()
        # per tenant: when requests were opened / loop retries made (budget)
        self._recent_opens: dict[str, deque[float]] = {}
        self._recent_loop_retries: dict[str, deque[float]] = {}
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
            self.metrics.backend_queue_length.labels(backend=rt.cfg.name).set_function(
                _waiting_of(rt.admission)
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
        never waits out one timeout per backend, and a request whose expected
        wait is longer than `max_wait_s` (or the time left) is refused at once
        instead of joining. A backend that failed this request in phase 1 is
        not queued on again. A busy answer (429/503) is retried once on the
        same slot and never counts against the circuit. When nothing can take
        the request, NoBackendAvailable carries the reason and a Retry-After
        estimated from the queue.
        """
        cands = self.candidates(model, allow_hosted=allow_hosted)
        if not cands:
            raise NoBackendAvailable(model, "no configured backend serves this model")

        errors: list[str] = []
        reasons: list[str] = []
        last_busy = False
        failed: set[str] = set()  # backends that already failed this request
        # Phase 1: a free slot anywhere, no waiting.
        for rt in cands:
            permit = rt.breaker.acquire()
            if permit is None:
                continue
            if not await rt.admission.try_acquire():
                rt.breaker.release(permit)
                continue
            try:
                handle = await self._open_slot(rt, req, model, permit, 0.0)
                handle.fallback_from = list(errors)
                return handle
            except UpstreamError as exc:
                errors.append(f"{rt.cfg.name}:{exc.kind}")
                last_busy = is_busy(exc)
                failed.add(rt.cfg.name)
                await self._failed(rt, permit, exc)
                continue

        # Phase 2: wait in one queue. The circuit permit is taken only once a
        # slot is ours, so a waiting request never holds a half-open probe.
        deadline: float | None = None
        tried: set[str] = set(failed)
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
            rt = min(with_room, key=self.expected_wait_s)
            tried.add(rt.cfg.name)
            if deadline is None:
                deadline = time.perf_counter() + self.queue_timeout_s(rt)
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            # Do not join a queue we would not get through in time: refusing
            # now costs the client nothing, waiting costs it the whole wait.
            # Without max_wait_s, "in time" means finishing, not just
            # starting, before the queue timeout runs out.
            if rt.cfg.max_wait_s:
                limit = min(rt.cfg.max_wait_s, remaining)
            else:
                limit = remaining - self.service_estimate_s(rt)
            if self.expected_wait_s(rt) > limit:
                self._refuse(rt, "wait_too_long", reasons)
                continue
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
                handle = await self._open_slot(rt, req, model, permit, waited)
                handle.fallback_from = list(errors)
                return handle
            except UpstreamError as exc:
                errors.append(f"{rt.cfg.name}:{exc.kind}")
                last_busy = is_busy(exc)
                await self._failed(rt, permit, exc)
                continue

        if not reasons and last_busy:
            reasons.append("backend_busy")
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
        refusal = NoBackendAvailable(model, detail)
        retry = self.retry_after_s(cands)
        if retry is not None:
            refusal.headers["retry-after"] = str(retry)
        refusal.headers["x-gateway-refusal"] = reasons[-1] if reasons else "upstream_error"
        raise refusal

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
            est: float | None
            if rt.breaker.available():
                est = self.expected_wait_s(rt)
            else:
                est = rt.breaker.seconds_until_retry()
            if est is not None and (best is None or est < best):
                best = est
        if best is None:
            return None
        return max(1, math.ceil(best * random.uniform(1.0, 1.25)))

    def service_estimate_s(self, rt: BackendRuntime) -> float:
        """How long a request holds a slot on this backend, as best known.

        The measured average once requests have completed. Before that, the
        configured guess (`expected_service_s`, else queue_timeout_s / 10),
        raised to the age of the oldest running request: that request has
        held its slot at least that long already.
        """
        if rt.admission.service_s is not None:
            return rt.admission.service_s
        guess = rt.cfg.expected_service_s or self.queue_timeout_s(rt) / 10
        if rt.running:
            oldest = min(h.slot_t0 for h in rt.running)
            return max(guess, time.perf_counter() - oldest)
        return guess

    def queue_timeout_s(self, rt: BackendRuntime) -> float:
        if self.admission_timeout_s is not None:
            return self.admission_timeout_s
        return rt.cfg.queue_timeout_s

    def expected_wait_s(self, rt: BackendRuntime) -> float:
        now = time.perf_counter()
        return rt.admission.estimated_wait_s(
            fallback_service_s=self.service_estimate_s(rt),
            ages=[now - h.slot_t0 for h in rt.running],
        )

    async def _open_slot(
        self,
        rt: BackendRuntime,
        req: ChatCompletionRequest,
        model: str,
        permit: str | None,
        queue_wait_s: float,
    ) -> StreamHandle:
        """Open a stream on a slot we hold, retrying once if the backend is busy."""
        try:
            return await self._open_one(rt, req, model, permit, queue_wait_s)
        except UpstreamError as exc:
            if not is_busy(exc):
                raise
            self.metrics.upstream_busy.labels(backend=rt.cfg.name, outcome="retried").inc()
        await asyncio.sleep(BUSY_RETRY_S * random.uniform(0.5, 1.5))
        return await self._open_one(rt, req, model, permit, queue_wait_s)

    async def _failed(self, rt: BackendRuntime, permit: str | None, exc: UpstreamError) -> None:
        if exc.kind == "blank_answer":
            # The backend works; the model gave an empty answer to this prompt.
            # Not a reason to open its circuit.
            rt.breaker.release(permit)
        elif is_busy(exc):
            # Overloaded is not broken: give the permit back without counting
            # a failure. A backend that is down fails its connects and health
            # checks instead, and those still open the circuit.
            rt.breaker.release(permit)
            self.metrics.upstream_busy.labels(backend=rt.cfg.name, outcome="gave_up").inc()
        else:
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
        key = _blank_key(rt.cfg.name, upstream_model, req)
        level = await self._shared_loop_level(key) if self.settings.loop_retry else 0
        loop_known = level > 0
        if loop_known:
            self._loop_memo.move_to_end(key)
            self.metrics.repeat_loops.labels(backend=rt.cfg.name, outcome="remembered").inc()
            temps = self.settings.loop_temperatures or (self.settings.loop_temperature, 1.0)
            req = with_loop_retry(req, temps[min(level, len(temps)) - 1])
        retry = self.settings.blank_answer_retry
        changed = nudged(req) if retry else None
        remembered = retry and changed is not None and key in self._blank_memo
        attempts: list[ChatCompletionRequest] = [req]
        if changed is not None:
            if remembered:
                self._blank_memo.move_to_end(key)
                attempts = [changed]
            else:
                attempts.append(changed)
        for i, attempt in enumerate(attempts):
            gen, first = await self._first_event(rt, attempt, upstream_model)
            if not (retry and is_blank(first)):
                break
            await gen.aclose()
            if i + 1 < len(attempts):
                self.metrics.upstream_requests.labels(backend=rt.cfg.name, outcome="attempt").inc()
                log.info("backend %s gave a blank answer; asking once more", rt.cfg.name)
                continue
            self.metrics.backend_inflight.labels(backend=rt.cfg.name).dec()
            outcome = (
                "remembered_blank"
                if remembered
                else "retried_blank"
                if len(attempts) > 1
                else "not_retried"
            )
            self.metrics.blank_answers.labels(backend=rt.cfg.name, outcome=outcome).inc()
            raise UpstreamError(
                "the model gave an empty answer" + (" twice" if len(attempts) > 1 else ""),
                kind="blank_answer",
            )
        if attempts[i] is not req:  # the changed form gave the answer
            outcome = "remembered_ok" if remembered else "retried_ok"
            self.metrics.blank_answers.labels(backend=rt.cfg.name, outcome=outcome).inc()
            self._blank_memo[key] = None
            self._blank_memo.move_to_end(key)
            while len(self._blank_memo) > max(0, self.settings.blank_answer_memo_size):
                self._blank_memo.popitem(last=False)
        handle = StreamHandle(rt, permit, gen, first, self, queue_wait_s)
        handle.slot_t0 = slot_t0
        handle.blank_retries = i  # extra upstream calls made on this slot
        handle.memo_key = key
        handle.loop_penalised = loop_known
        handle.loop_level = level
        handle.upstream_model = upstream_model
        handle.temperature = req.temperature
        handle.prompt_text = req.last_user_text()
        return handle

    # Loop markers in Redis (exact prompt only, as a keyed hash, 24 h expiry):
    # shared by every gateway copy and kept over restarts. The in-memory memo
    # is always kept as well, so when Redis fails the gateway goes on with
    # what this copy has seen (counted in gateway_loop_store_errors_total).
    async def _redis_key(self, key: str) -> str:
        if self._shared_hash_key is None:
            assert self.loop_store is not None
            k = self.settings.log_hash_key
            if not k:
                await self.loop_store.set("gw:loop:hashkey", secrets.token_hex(32), nx=True)
                k = await self.loop_store.get("gw:loop:hashkey")
                k = k.decode() if isinstance(k, bytes) else str(k)
            self._shared_hash_key = k.encode()
        return (
            "gw:loop:" + hmac.new(self._shared_hash_key, key.encode(), hashlib.sha256).hexdigest()
        )

    async def _shared_loop_level(self, key: str) -> int:
        level = self._loop_level(key)
        if self.loop_store is None:
            return level
        try:
            raw = await asyncio.wait_for(
                self.loop_store.get(await self._redis_key(key)), timeout=0.2
            )
        except Exception:
            self.metrics.loop_store_errors.labels(op="get").inc()
            return level
        self._flush_outbox()  # Redis answers again: send what it missed
        if raw is None:
            if level:  # read-repair: this copy knows a loop Redis lost
                self._schedule_store(key, level)
            return level
        try:
            level = int(raw)
        except (TypeError, ValueError):
            return 0
        level = max(level, self._loop_level(key))
        self._loop_memo[key] = (level, time.monotonic())
        return level

    def _schedule_store(self, key: str, level: int) -> None:
        task = asyncio.ensure_future(self._store_loop(key, level))
        self._store_tasks.add(task)
        task.add_done_callback(self._store_tasks.discard)

    def _flush_outbox(self) -> None:
        while self._loop_outbox:
            key, level = self._loop_outbox.popitem(last=False)
            if self._loop_level(key):  # not expired meanwhile
                self._schedule_store(key, level)

    async def _store_loop(self, key: str, level: int) -> None:
        assert self.loop_store is not None
        try:
            await asyncio.wait_for(
                self.loop_store.set(
                    await self._redis_key(key), level, ex=max(1, int(self.settings.loop_memo_ttl_s))
                ),
                timeout=0.5,
            )
        except Exception:
            self.metrics.loop_store_errors.labels(op="set").inc()
            self._loop_outbox[key] = level
            self._loop_outbox.move_to_end(key)
            while len(self._loop_outbox) > max(0, self.settings.loop_memo_size):
                self._loop_outbox.popitem(last=False)

    def _loop_level(self, key: str) -> int:
        entry = self._loop_memo.get(key)
        if entry is None:
            return 0
        if time.monotonic() - entry[1] > self.settings.loop_memo_ttl_s:
            del self._loop_memo[key]
            return 0
        return entry[0]

    def fingerprint(self, text: str) -> str:
        """A keyed hash for logs: the same text gives the same value (within
        this process, or across processes sharing GATEWAY_LOG_HASH_KEY), but
        without the key it cannot be checked against guessed text."""
        return hmac.new(self._hash_key, text.encode(), hashlib.sha256).hexdigest()[:16]

    def loop_health(self, backend: str, model: str, *, looped: bool) -> None:
        """A passive heartbeat for loops: the share of a model's recent
        answers that looped. When it passes loop_health_alert (with enough
        answers to tell), the model is marked degraded (a gauge and one
        warning), and cleared again when it drops back below half of that.
        Loops that sampling does not cure show up here."""
        if not model:
            return
        s = self.settings
        k = (backend, model)
        q = self._loop_samples.setdefault(k, deque(maxlen=max(1, s.loop_health_window)))
        q.append(looped)
        rate = sum(q) / len(q)
        self.metrics.loop_rate.labels(backend=backend, model=model).set(rate)
        enough = len(q) >= min(20, q.maxlen or 1)
        if k not in self._loop_degraded and enough and rate >= s.loop_health_alert:
            self._loop_degraded.add(k)
            self.metrics.loop_degraded.labels(backend=backend, model=model).set(1)
            log.warning(
                "model %s on %s loops in %.0f%% of its last %d answers",
                model,
                backend,
                rate * 100,
                len(q),
            )
        elif k in self._loop_degraded and rate < s.loop_health_alert / 2:
            self._loop_degraded.discard(k)
            self.metrics.loop_degraded.labels(backend=backend, model=model).set(0)
            log.warning("model %s on %s: loops back to %.0f%%", model, backend, rate * 100)

    def note_open(self, tenant: str) -> None:
        """A request was opened for this tenant (the loop-retry budget's base)."""
        q = self._recent_opens.setdefault(tenant, deque(maxlen=100_000))
        q.append(time.monotonic())

    def loop_retry_allowed(self, tenant: str) -> bool:
        """Within this tenant's loop-retry budget: retries over the window at
        most loop_retry_budget of its requests in it (one always allowed). Per
        tenant, so one tenant sending looping prompts cannot use up the retries
        of the others; the tenant's own rate limits apply to every call too."""
        now = time.monotonic()
        horizon = now - self.settings.loop_retry_window_s
        opens = self._recent_opens.setdefault(tenant, deque(maxlen=100_000))
        retries = self._recent_loop_retries.setdefault(tenant, deque(maxlen=100_000))
        for q in (opens, retries):
            while q and q[0] < horizon:
                q.popleft()
        allowed = max(1.0, self.settings.loop_retry_budget * len(opens))
        if len(retries) + 1 > allowed:
            return False
        retries.append(now)
        return True

    def remember_loop(self, backend: str, key: str) -> None:
        """A backend aborted this prompt's answer in a repetition loop."""
        if not (self.settings.loop_retry and key):
            return
        level = min(self._loop_level(key) + 1, 99)
        self._loop_memo[key] = (level, time.monotonic())
        self._loop_memo.move_to_end(key)
        if self.loop_store is not None:
            self._schedule_store(key, level)
        while len(self._loop_memo) > max(0, self.settings.loop_memo_size):
            self._loop_memo.popitem(last=False)

    async def _first_event(
        self, rt: BackendRuntime, req: ChatCompletionRequest, upstream_model: str
    ) -> tuple[AsyncGenerator[UpstreamEvent, None], UpstreamEvent]:
        """Start a stream and read up to its first meaningful event."""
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
        return gen, first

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
