"""OpenAI-compatible request/response schemas.

We are deliberately permissive on input (`extra="allow"`) and strict on the
fields we actually reason about. Unknown sampling params are forwarded to
upstreams, which is what real gateways do.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Role = Literal["system", "developer", "user", "assistant", "tool"]


class Message(BaseModel):
    # Strict: no "64" -> 64, false -> 0.0 or 0 -> False coercion of client input.
    model_config = ConfigDict(extra="allow", strict=True)
    role: Role
    content: str | list[dict[str, Any]] | None = None
    name: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None

    def text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        if isinstance(self.content, list):
            parts = []
            for part in self.content:
                if isinstance(part, dict) and part.get("type") == "text":
                    parts.append(str(part.get("text", "")))
            return " ".join(parts)
        return ""

    def has_image(self) -> bool:
        if isinstance(self.content, list):
            return any(
                isinstance(p, dict) and p.get("type") in {"image_url", "input_image"}
                for p in self.content
            )
        return False


class StreamOptions(BaseModel):
    # Strict: no "64" -> 64, false -> 0.0 or 0 -> False coercion of client input.
    model_config = ConfigDict(extra="allow", strict=True)
    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    # Strict: no "64" -> 64, false -> 0.0 or 0 -> False coercion of client input.
    model_config = ConfigDict(extra="allow", strict=True)
    model: str
    messages: list[Message] = Field(min_length=1)
    stream: bool = False
    stream_options: StreamOptions | None = None
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    max_completion_tokens: int | None = None
    # Only n=1 is served; the bounds document that, _validate enforces it
    # with a clearer message than pydantic's.
    n: int = Field(1, json_schema_extra={"minimum": 1, "maximum": 1})
    stop: str | list[str] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any | None = None
    user: str | None = None

    @model_validator(mode="after")
    def _validate(self) -> ChatCompletionRequest:
        if not self.messages:
            raise ValueError("messages must not be empty")
        if self.n != 1:
            # The pipeline streams, caches and accounts a single choice. Fail
            # loudly instead of silently returning one choice for n > 1.
            raise ValueError("only n=1 is supported")
        return self

    @property
    def completion_limit(self) -> int | None:
        return self.max_tokens if self.max_tokens is not None else self.max_completion_tokens

    def last_user_text(self) -> str:
        for msg in reversed(self.messages):
            if msg.role == "user":
                return msg.text()
        return self.messages[-1].text()

    def cacheable(self, max_temperature: float) -> tuple[bool, str]:
        """Return (eligible, reason_if_not). Conservative by design."""
        if self.n != 1:
            return False, "n>1"
        if self.tools:
            return False, "tools"
        if self.tool_choice not in (None, "none"):
            return False, "tool_choice"
        if any(m.tool_calls for m in self.messages):
            return False, "tool_history"
        if any(m.has_image() for m in self.messages):
            return False, "multimodal"
        if self.temperature is not None and self.temperature > max_temperature:
            return False, "temperature"
        if self.messages[-1].role != "user":
            return False, "not_user_turn"
        return True, ""


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def make(cls, prompt: int, completion: int) -> Usage:
        return cls(
            prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
        )


class GatewayMeta(BaseModel):
    """Additive, namespaced metadata. Never replaces standard fields."""

    request_id: str
    cache: Literal["hit", "miss", "bypass", "disabled", "error"]
    cache_similarity: float | None = None
    backend: str | None = None
    upstream_calls: int = 0
    ttft_ms: float | None = None
    total_ms: float | None = None
    stream_truncated: bool = False
    fallback_from: list[str] = Field(default_factory=list)


class Choice(BaseModel):
    index: int = 0
    message: dict[str, Any]
    finish_reason: str | None = "stop"


class ChatCompletionResponse(BaseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: list[Choice]
    usage: Usage | None = None
    gateway: GatewayMeta | None = None


def new_completion_id() -> str:
    return "chatcmpl-" + uuid.uuid4().hex[:24]


def now_ts() -> int:
    return int(time.time())
