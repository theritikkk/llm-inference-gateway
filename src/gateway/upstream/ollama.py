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


class OllamaAdapter:
    def __init__(self, cfg: BackendConfig) -> None:
        self.cfg = cfg
        self.client = httpx.AsyncClient(
            base_url=cfg.base_url,
            timeout=httpx.Timeout(
                connect=cfg.connect_timeout_s,
                read=read_timeout_s(cfg),
                write=10.0,
                pool=cfg.connect_timeout_s,
            ),
            limits=connection_limits(cfg),
            headers=cfg.extra_headers,
        )

    def _payload(self, req: ChatCompletionRequest, upstream_model: str) -> dict[str, Any]:
        options: dict[str, Any] = dict(self.cfg.options)
        if req.temperature is not None:
            options["temperature"] = req.temperature
        if req.top_p is not None:
            options["top_p"] = req.top_p
        if req.completion_limit is not None:
            options["num_predict"] = req.completion_limit
        if req.stop:
            options["stop"] = req.stop if isinstance(req.stop, list) else [req.stop]
        extra = req.model_extra or {}
        for name in ("frequency_penalty", "presence_penalty", "repeat_penalty"):
            value = extra.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                options[name] = value
        payload: dict[str, Any] = {
            "model": upstream_model,
            "messages": [self._message(m) for m in req.messages],
            "stream": True,
            "options": options,
            "keep_alive": "10m",
        }
        if req.tools:
            payload["tools"] = req.tools
        response_format = getattr(req, "response_format", None)
        if isinstance(response_format, dict) and response_format.get("type") == "json_object":
            payload["format"] = "json"
        seed = getattr(req, "seed", None)
        if seed is not None:
            options["seed"] = seed
        return payload

    @staticmethod
    def _message(m) -> dict[str, Any]:
        role = "system" if m.role == "developer" else m.role
        out: dict[str, Any] = {"role": role, "content": m.text()}
        if m.tool_calls:
            out["tool_calls"] = m.tool_calls
        if m.name:
            out["name"] = m.name
        return out

    async def stream_chat(
        self, req: ChatCompletionRequest, upstream_model: str
    ) -> AsyncGenerator[UpstreamEvent, None]:
        payload = self._payload(req, upstream_model)
        try:
            async with self.client.stream("POST", "/api/chat", json=payload) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode(errors="replace")[:500]
                    raise self._http_error(resp.status_code, body)
                saw_done = False
                clock = StreamClock(self.cfg)
                async for line in clock.lines(resp):
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if obj.get("error"):
                        # Ollama ends a failed generation with an error line and no
                        # "done": say what it said instead of a bare "truncated".
                        text = str(obj["error"])
                        kind = "repeat_limit" if "repeat limit" in text else "upstream_error_event"
                        raise UpstreamError(f"upstream: {text}", kind=kind)
                    msg = obj.get("message") or {}
                    content = msg.get("content") or ""
                    delta: dict[str, Any] = {}
                    if content:
                        delta["content"] = content
                    if msg.get("tool_calls"):
                        delta["tool_calls"] = msg["tool_calls"]
                    if obj.get("done") or delta:
                        clock.started = True
                    if obj.get("done"):
                        saw_done = True
                        usage = usage_from_counts(
                            obj.get("prompt_eval_count"), obj.get("eval_count")
                        )
                        yield UpstreamEvent(
                            delta=delta,
                            content=content or None,
                            finish_reason=self._finish(obj.get("done_reason")),
                            usage=usage,
                            raw=obj,
                        )
                        break
                    if delta:
                        yield UpstreamEvent(delta=delta, content=content or None, raw=obj)
                if not saw_done:
                    raise UpstreamError(
                        "upstream closed the stream before the final event",
                        kind="truncated",
                    )
        except httpx.ReadTimeout as exc:
            raise UpstreamError("upstream stalled mid-stream", kind="stall") from exc
        except httpx.ConnectError as exc:
            raise UpstreamError(f"cannot connect to {self.cfg.name}", kind="connect") from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(f"upstream transport error: {exc}", kind="transport") from exc

    @staticmethod
    def _finish(reason: str | None) -> str:
        if reason in {"length", "max_tokens"}:
            return "length"
        return "stop"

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
            retryable=status == 404,
        )

    async def health(self) -> bool:
        try:
            resp = await self.client.get(self.cfg.health_path or "/api/tags", timeout=2.0)
            return resp.status_code == 200
        except httpx.HTTPError:
            return False

    async def close(self) -> None:
        await self.client.aclose()
