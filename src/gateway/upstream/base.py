from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from ..config import BackendConfig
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
