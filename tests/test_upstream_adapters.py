"""OpenAI SSE and Ollama NDJSON adapters against scripted HTTP transports.

These cover the failure contract the README makes claims about: status
mapping, the stream_options fallback, truncation, stalls and connect errors.
"""

import asyncio
import json

import httpx
import pytest

from gateway.config import BackendConfig
from gateway.errors import UpstreamError
from gateway.upstream.ollama import OllamaAdapter
from gateway.upstream.openai import OpenAIAdapter
from tests.conftest import chat_req


def _openai(handler, **cfg) -> OpenAIAdapter:
    adapter = OpenAIAdapter(
        BackendConfig(name="hosted", kind="openai", base_url="http://up", api_key="sk-x", **cfg)
    )
    adapter.client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://up", headers=adapter.client.headers
    )
    return adapter


def _ollama(handler) -> OllamaAdapter:
    adapter = OllamaAdapter(BackendConfig(name="local", kind="ollama", base_url="http://up"))
    adapter.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://up")
    return adapter


def _sse(*objs, done: bool = True) -> bytes:
    lines = [f"data: {json.dumps(o)}\n\n" for o in objs]
    if done:
        lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def _chunk(content=None, finish=None, usage=None):
    obj = {"choices": [{"delta": {"content": content} if content else {}, "finish_reason": finish}]}
    if usage:
        obj["usage"] = usage
    return obj


async def _collect(adapter, req=None):
    req = req or chat_req("hello", max_tokens=16)
    return [e async for e in adapter.stream_chat(req, "upstream-model")]


# --- OpenAI ---------------------------------------------------------------


async def test_openai_happy_path_payload_and_usage():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        body = _sse(
            _chunk("Hel"),
            _chunk("lo", finish="stop"),
            {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
        )
        return httpx.Response(200, content=body)

    adapter = _openai(handler)
    events = await _collect(adapter)
    await adapter.close()

    assert "".join(e.content or "" for e in events) == "Hello"
    assert events[1].finish_reason == "stop"
    assert events[-1].usage.total_tokens == 5
    assert seen["auth"] == "Bearer sk-x"
    assert seen["body"]["model"] == "upstream-model"
    assert seen["body"]["max_tokens"] == 16
    assert seen["body"]["stream_options"] == {"include_usage": True}


async def test_openai_retries_without_stream_options_when_rejected():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if "stream_options" in body:
            return httpx.Response(400, text="unknown field stream_options")
        return httpx.Response(200, content=_sse(_chunk("ok", finish="stop")))

    adapter = _openai(handler)
    events = await _collect(adapter)
    await adapter.close()
    assert len(calls) == 2
    assert "stream_options" not in calls[1]
    assert events[0].content == "ok"


@pytest.mark.parametrize(
    ("status", "kind", "retryable"),
    [
        (429, "throttled", True),
        (500, "upstream_5xx", True),
        (503, "upstream_5xx", True),
        (400, "upstream_4xx", False),
        (401, "upstream_4xx", False),
        (404, "upstream_4xx", True),
    ],
)
async def test_openai_status_mapping(status, kind, retryable):
    adapter = _openai(lambda r: httpx.Response(status, text="nope"))
    with pytest.raises(UpstreamError) as info:
        await _collect(adapter)
    await adapter.close()
    assert info.value.kind == kind
    assert info.value.status_code == status
    assert info.value.retryable is retryable


async def test_openai_stream_without_finish_reason_is_truncated():
    adapter = _openai(lambda r: httpx.Response(200, content=_sse(_chunk("partial"), done=False)))
    with pytest.raises(UpstreamError) as info:
        await _collect(adapter)
    await adapter.close()
    assert info.value.kind == "truncated"


async def test_openai_missing_done_sentinel_is_still_success():
    adapter = _openai(
        lambda r: httpx.Response(200, content=_sse(_chunk("x", finish="stop"), done=False))
    )
    events = await _collect(adapter)
    await adapter.close()
    assert events[0].finish_reason == "stop"
    assert events[-1].raw == {"gateway": "missing_done_sentinel"}


async def test_openai_skips_garbage_lines():
    body = b": keepalive\n\ndata: not-json\n\n" + _sse(_chunk("ok", finish="stop"))
    adapter = _openai(lambda r: httpx.Response(200, content=body))
    events = await _collect(adapter)
    await adapter.close()
    assert [e.content for e in events] == ["ok"]


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (httpx.ReadTimeout("slow"), "stall"),
        (httpx.ConnectError("refused"), "connect"),
        (httpx.RemoteProtocolError("reset"), "transport"),
    ],
)
async def test_openai_transport_errors(exc, kind):
    def handler(request):
        raise exc

    adapter = _openai(handler)
    with pytest.raises(UpstreamError) as info:
        await _collect(adapter)
    await adapter.close()
    assert info.value.kind == kind


async def test_openai_health():
    ok = _openai(lambda r: httpx.Response(200, json={"data": []}))
    down = _openai(lambda r: httpx.Response(502))
    assert await ok.health() is True
    assert await down.health() is False
    await ok.close()
    await down.close()


# --- Ollama ---------------------------------------------------------------


def _ndjson(*objs) -> bytes:
    return "".join(json.dumps(o) + "\n" for o in objs).encode()


async def test_ollama_happy_path_and_payload():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            content=_ndjson(
                {"message": {"content": "Hi"}, "done": False},
                {
                    "message": {"content": "!"},
                    "done": True,
                    "done_reason": "length",
                    "prompt_eval_count": 4,
                    "eval_count": 2,
                },
            ),
        )

    adapter = _ollama(handler)
    req = chat_req("hello", temperature=0.2, max_tokens=8)
    events = await _collect(adapter, req)
    await adapter.close()

    assert seen["path"] == "/api/chat"
    assert seen["body"]["options"] == {"temperature": 0.2, "num_predict": 8}
    assert "".join(e.content or "" for e in events) == "Hi!"
    assert events[-1].finish_reason == "length"
    assert events[-1].usage.total_tokens == 6


async def test_ollama_stream_without_done_is_truncated():
    adapter = _ollama(
        lambda r: httpx.Response(200, content=_ndjson({"message": {"content": "a"}, "done": False}))
    )
    with pytest.raises(UpstreamError) as info:
        await _collect(adapter)
    await adapter.close()
    assert info.value.kind == "truncated"


@pytest.mark.parametrize(
    ("status", "kind", "retryable"),
    [
        (429, "throttled", True),
        (500, "upstream_5xx", True),
        (404, "upstream_4xx", True),
        (400, "upstream_4xx", False),
    ],
)
async def test_ollama_status_mapping(status, kind, retryable):
    adapter = _ollama(lambda r: httpx.Response(status, text="model not found"))
    with pytest.raises(UpstreamError) as info:
        await _collect(adapter)
    await adapter.close()
    assert info.value.kind == kind
    assert info.value.retryable is retryable


async def test_ollama_stall_and_health():
    def stall(request):
        raise httpx.ReadTimeout("slow")

    adapter = _ollama(stall)
    with pytest.raises(UpstreamError) as info:
        await _collect(adapter)
    assert info.value.kind == "stall"
    assert await adapter.health() is False
    await adapter.close()

    healthy = _ollama(lambda r: httpx.Response(200, json={"models": []}))
    assert await healthy.health() is True
    await healthy.close()


async def test_ollama_backend_options_are_sent_under_the_request_options():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=_ndjson({"message": {"content": "x"}, "done": True}))

    adapter = _ollama(handler)
    adapter.cfg.options = {"num_ctx": 20480, "temperature": 0.9}
    await _collect(adapter, chat_req("hello", temperature=0.2))
    await adapter.close()
    # num_ctx always goes; the request's own temperature wins over the backend's.
    assert seen["body"]["options"]["num_ctx"] == 20480
    assert seen["body"]["options"]["temperature"] == 0.2
    assert adapter.cfg.options == {"num_ctx": 20480, "temperature": 0.9}  # not mutated


def test_backend_options_parse_from_config():
    from gateway.config import BackendConfig

    raw = {"name": "o", "kind": "ollama", "base_url": "u", "options": {"num_ctx": 8192}}
    assert BackendConfig.from_dict(raw).options == {"num_ctx": 8192}
    assert BackendConfig.from_dict({**raw, "options": {}}).options == {}


# --- silence limits: a long prompt read is not a stall ----------------------


class _Slow(httpx.AsyncByteStream):
    """Yields chunks after the given delays (seconds)."""

    def __init__(self, parts):
        self.parts = parts

    async def __aiter__(self):
        for delay, chunk in self.parts:
            await asyncio.sleep(delay)
            yield chunk


def _ollama_slow(parts, first_s=0.5, idle_s=0.05):
    adapter = _ollama(lambda r: httpx.Response(200, stream=_Slow(parts)))
    adapter.cfg.first_token_timeout_s = first_s
    adapter.cfg.stream_idle_timeout_s = idle_s
    return adapter


def _line(content, done=False):
    obj = {"message": {"content": content}, "done": done}
    if done:
        obj.update(done_reason="stop", prompt_eval_count=1, eval_count=2)
    return (json.dumps(obj) + "\n").encode()


async def test_long_prompt_read_longer_than_the_idle_limit_is_not_a_stall():
    # 0.2 s of silence before the first token: over the 0.05 s idle limit,
    # within the 0.5 s first-token limit.
    adapter = _ollama_slow([(0.2, _line("a")), (0.01, _line("b", done=True))])
    events = await _collect(adapter)
    await adapter.close()
    assert "".join(e.content or "" for e in events) == "ab"


async def test_silence_after_the_first_token_is_a_stall():
    adapter = _ollama_slow([(0.0, _line("a")), (0.2, _line("b", done=True))])
    with pytest.raises(UpstreamError) as info:
        await _collect(adapter)
    await adapter.close()
    assert info.value.kind == "stall"


async def test_no_first_token_within_the_first_token_limit():
    adapter = _ollama_slow([(1.0, _line("a", done=True))], first_s=0.1)
    with pytest.raises(UpstreamError) as info:
        await _collect(adapter)
    await adapter.close()
    assert info.value.kind == "ttft_timeout"


async def test_openai_long_prompt_read_is_not_a_stall():
    def sse(obj):
        return f"data: {json.dumps(obj)}\n\n".encode()

    parts = [
        (0.2, sse({"choices": [{"delta": {"content": "a"}}]})),
        (0.01, sse({"choices": [{"delta": {}, "finish_reason": "stop"}]})),
        (0.0, b"data: [DONE]\n\n"),
    ]
    adapter = _openai(lambda r: httpx.Response(200, stream=_Slow(parts)))
    adapter.cfg.first_token_timeout_s = 0.5
    adapter.cfg.stream_idle_timeout_s = 0.05
    events = await _collect(adapter)
    await adapter.close()
    assert "".join(e.content or "" for e in events) == "a"
