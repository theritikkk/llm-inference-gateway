from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any, Protocol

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
