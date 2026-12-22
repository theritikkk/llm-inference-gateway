from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from ..config import BackendConfig
from ..errors import UpstreamError
from ..schemas import ChatCompletionRequest, Usage


@dataclass(slots=True)
class UpstreamEvent:
    """Normalized across Ollama NDJSON and OpenAI SSE."""

    delta: dict[str, Any] = field(default_factory=dict)
    content: str | None = None
    finish_reason: str | None = None
    usage: Usage | None = None
    raw: dict[str, Any] | None = None

    @property
    def meaningful(self) -> bool:
        """Can we commit an HTTP 200 to the client on this event?"""
        return bool(self.content) or bool(self.delta.get("tool_calls")) or bool(self.finish_reason)


class Adapter(Protocol):
    cfg: BackendConfig

    def stream_chat(
        self, req: ChatCompletionRequest, upstream_model: str
    ) -> AsyncGenerator[UpstreamEvent, None]: ...

    async def health(self) -> bool: ...

    async def close(self) -> None: ...


def usage_from_counts(prompt: int | None, completion: int | None) -> Usage:
    p = max(0, int(prompt or 0))
    c = max(0, int(completion or 0))
    return Usage(prompt_tokens=p, completion_tokens=c, total_tokens=p + c)


def estimate_tokens(text: str) -> int:
    """Cheap, stable heuristic for admission control; not billing-accurate."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


# Connections kept beyond max_concurrency, for health checks and for streams
# that are still closing after their slot was released.
CONNECTION_HEADROOM = 8


def connection_limits(cfg: BackendConfig) -> httpx.Limits:
    """HTTP connection pool sized to the backend's concurrency.

    httpx's default pool is 100 connections with a pool wait of
    `connect_timeout_s`. Above 100 concurrent streams that pool became a second,
    hidden queue: requests the router had admitted waited there, then failed as
    transport errors that counted against the circuit breaker. The router's
    admission is the only queue; the pool just has to be big enough for it.
    """
    if cfg.max_concurrency <= 0:
        return httpx.Limits(max_connections=None, max_keepalive_connections=100)
    n = cfg.max_concurrency + CONNECTION_HEADROOM
    return httpx.Limits(max_connections=n, max_keepalive_connections=n)


def read_timeout_s(cfg: BackendConfig) -> float:
    """httpx read timeout: a backstop only; StreamClock enforces the real limits."""
    return max(cfg.stream_idle_timeout_s, cfg.first_token_timeout_s)


class StreamClock:
    """Silence limits for one upstream stream.

    A model sends nothing while it reads the prompt, which for a long prompt
    on a local model takes minutes. So the wait for the first event is bounded
    by `first_token_timeout_s` and only the gaps after it by
    `stream_idle_timeout_s`. With a single httpx read timeout (the idle one)
    the prompt read itself was cut off as a "stall", however high the
    first-token timeout was set.
    """

    def __init__(self, cfg: BackendConfig) -> None:
        self.first_s = cfg.first_token_timeout_s
        self.idle_s = cfg.stream_idle_timeout_s
        self.started = False

    async def lines(self, resp: httpx.Response) -> AsyncIterator[str]:
        it = resp.aiter_lines().__aiter__()
        while True:
            limit = self.idle_s if self.started else self.first_s
            try:
                async with asyncio.timeout(limit):
                    line = await it.__anext__()
            except StopAsyncIteration:
                return
            except TimeoutError as exc:
                if self.started:
                    raise UpstreamError("upstream stalled mid-stream", kind="stall") from exc
                raise UpstreamError(
                    f"no first token within {self.first_s:.0f}s", kind="ttft_timeout"
                ) from exc
            yield line
