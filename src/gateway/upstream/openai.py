from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any

import httpx

from ..config import BackendConfig
from ..errors import UpstreamError
from ..schemas import ChatCompletionRequest
from .base import (
    StreamClock,
    UpstreamEvent,
    connection_limits,
    read_timeout_s,
    usage_from_counts,
)


class OpenAIAdapter:
    """Adapter for any OpenAI-compatible /v1/chat/completions server."""

    def __init__(self, cfg: BackendConfig) -> None:
        self.cfg = cfg
        headers = {"content-type": "application/json", **cfg.extra_headers}
        if cfg.api_key:
            headers["authorization"] = f"Bearer {cfg.api_key}"
        self.client = httpx.AsyncClient(
            base_url=cfg.base_url,
            timeout=httpx.Timeout(
                connect=cfg.connect_timeout_s,
                read=read_timeout_s(cfg),
                write=10.0,
                pool=cfg.connect_timeout_s,
            ),
            limits=connection_limits(cfg),
            headers=headers,
        )

    def _payload(
        self, req: ChatCompletionRequest, upstream_model: str, include_usage: bool
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": upstream_model,
            "messages": [m.model_dump(exclude_none=True) for m in req.messages],
            "stream": True,
        }
        if include_usage:
            payload["stream_options"] = {"include_usage": True}
        mapping = {
            "temperature": "temperature",
            "top_p": "top_p",
            "stop": "stop",
        }
        for src, dst in mapping.items():
            value = getattr(req, src, None)
            if value is not None:
                payload[dst] = value
        if req.completion_limit is not None:
            payload["max_tokens"] = req.completion_limit
        for key in (
            "seed",
            "presence_penalty",
            "frequency_penalty",
            "response_format",
            "logprobs",
            "top_logprobs",
            "tool_choice",
        ):
            value = getattr(req, key, None)
            if value is not None:
                payload[key] = value
        if req.tools:
            payload["tools"] = req.tools
        return payload

    async def stream_chat(
        self, req: ChatCompletionRequest, upstream_model: str
    ) -> AsyncGenerator[UpstreamEvent, None]:
        include_usage = True
        resp: httpx.Response | None = None
        cm = None
        try:
            for attempt in range(2):
                cm = self.client.stream(
                    "POST",
                    "/v1/chat/completions",
                    json=self._payload(req, upstream_model, include_usage),
                )
                resp = await cm.__aenter__()
                if resp.status_code == 200:
                    break
                status = resp.status_code
                body = (await resp.aread()).decode(errors="replace")[:800]
                await cm.__aexit__(None, None, None)
                cm = resp = None
                if attempt == 0 and include_usage and "stream_options" in body:
                    include_usage = False
                    continue
                raise self._http_error(status, body)

            assert resp is not None and cm is not None
            clock = StreamClock(self.cfg)
            saw_finish = False
            saw_done = False
            async for line in clock.lines(resp):
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data:
                    continue
                if data == "[DONE]":
                    saw_done = True
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                usage = None
                if obj.get("usage"):
                    u = obj["usage"]
                    usage = usage_from_counts(u.get("prompt_tokens"), u.get("completion_tokens"))
                choices = obj.get("choices") or []
                if not choices:
                    if usage:
                        yield UpstreamEvent(usage=usage, raw=obj)
                    continue
                choice = choices[0]
                delta = choice.get("delta") or {}
                finish = choice.get("finish_reason")
                if finish:
                    saw_finish = True
                content = delta.get("content")
                if content or delta.get("tool_calls") or finish or usage:
                    clock.started = True
                    yield UpstreamEvent(
                        delta=delta,
                        content=content,
                        finish_reason=finish,
                        usage=usage,
                        raw=obj,
                    )
            if not saw_finish:
                raise UpstreamError(
                    "upstream closed the stream before a finish_reason", kind="truncated"
                )
            if not saw_done:
                # Some compatible servers omit the sentinel. We have a complete
                # response, so treat it as success but expose the detail.
                yield UpstreamEvent(raw={"gateway": "missing_done_sentinel"})
        except httpx.ReadTimeout as exc:
            raise UpstreamError("upstream stalled mid-stream", kind="stall") from exc
        except httpx.ConnectError as exc:
            raise UpstreamError(f"cannot connect to {self.cfg.name}", kind="connect") from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(f"upstream transport error: {exc}", kind="transport") from exc
        finally:
            if cm is not None:
                await cm.__aexit__(None, None, None)

    @staticmethod
    def _http_error(status: int, body: str) -> UpstreamError:
        if status == 429:
            return UpstreamError(f"upstream throttled: {body}", kind="throttled", status_code=429)
        if status >= 500:
            return UpstreamError(
                f"upstream {status}: {body}", kind="upstream_5xx", status_code=status
            )
        return UpstreamError(
            f"upstream {status}: {body}",
            kind="upstream_4xx",
            status_code=status,
            retryable=status in {404, 408},
        )

    async def health(self) -> bool:
        path = self.cfg.health_path or "/v1/models"
        try:
            resp = await self.client.get(path, timeout=2.0)
            return resp.status_code < 500
        except httpx.HTTPError:
            return False

    async def close(self) -> None:
        await self.client.aclose()
