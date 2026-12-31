"""A model that falls into a repetition loop (qwen2.5:0.5b on one prompt).

Ollama aborts it with {"error": "prediction aborted, token repeat limit
reached"} and no "done". The gateway (A) says so instead of a bare
"truncated", (C) remembers the prompt and sends it with a frequency penalty
from then on, and (B) asks again at once when nothing was streamed yet.
"""

import json

import httpx

from gateway.cache import MemoryFlight, MemoryStore, SemanticCache
from gateway.errors import UpstreamError
from gateway.metrics import GatewayMetrics
from gateway.pipeline import Pipeline
from gateway.ratelimit import RateLimiter
from gateway.router import Router
from gateway.stats import Stats
from gateway.upstream.base import UpstreamEvent
from tests.conftest import chat_req, collect_sse, make_batcher, make_settings, make_tenant, unit
from tests.test_router import backend
from tests.test_upstream_adapters import _collect, _ollama

PROMPT = "Why is rejecting work early better than letting a queue grow?"


async def test_ollama_error_line_is_reported_as_repeat_limit():
    body = (
        json.dumps({"message": {"role": "assistant", "content": "rejection"}, "done": False})
        + "\n"
        + json.dumps({"error": "prediction aborted, token repeat limit reached"})
        + "\n"
    )
    adapter = _ollama(lambda request: httpx.Response(200, content=body.encode()))
    try:
        await _collect(adapter)
    except UpstreamError as exc:
        assert exc.kind == "repeat_limit"
        assert "token repeat limit reached" in exc.message
    else:
        raise AssertionError("expected an UpstreamError")


async def test_other_ollama_error_lines_are_reported_too():
    body = json.dumps({"error": "model ran out of memory"}) + "\n"
    adapter = _ollama(lambda request: httpx.Response(200, content=body.encode()))
    try:
        await _collect(adapter)
    except UpstreamError as exc:
        assert exc.kind == "upstream_error_event"
        assert "out of memory" in exc.message
    else:
        raise AssertionError("expected an UpstreamError")


async def test_penalties_are_sent_in_ollama_options():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        done = {"message": {"content": "ok"}, "done": True, "done_reason": "stop"}
        return httpx.Response(200, content=(json.dumps(done) + "\n").encode())

    req = chat_req("hi")
    req.frequency_penalty = 0.5
    await _collect(_ollama(handler), req)
    assert seen["options"]["frequency_penalty"] == 0.5


class Looper:
    """Loops (error after some text) unless the request is sampled (temperature > 0)."""

    def __init__(self):
        self.penalties: list[float | None] = []

    async def stream_chat(self, req, upstream_model):
        penalty = req.temperature or None
        self.penalties.append(penalty)
        if penalty:
            yield UpstreamEvent(delta={"content": "A clear answer."}, content="A clear answer.")
            yield UpstreamEvent(finish_reason="stop")
            return
        yield UpstreamEvent(delta={"content": "rejection rejection"}, content="rejection rejection")
        raise UpstreamError("upstream: token repeat limit reached", kind="repeat_limit")

    async def health(self):
        return True

    async def close(self):
        pass


def _pipeline(**settings):
    s = make_settings(backends=[backend("a", 0, 0)], **settings)
    metrics = GatewayMetrics(True)
    router = Router(s, metrics)
    looper = router.runtimes[0].adapter = Looper()
    store = MemoryStore(s.cache_max_entries, s.cache_ttl_s)
    cache = SemanticCache(s, store, make_batcher({PROMPT: unit(0.0)}), metrics, Stats())
    p = Pipeline(
        s, cache, router, RateLimiter(s, metrics, None), MemoryFlight(True), metrics, Stats()
    )
    return p, router, looper


def _count(router, outcome):
    return router.metrics.repeat_loops.labels(backend="a", outcome=outcome)._value.get()


async def test_streamed_loop_says_why_and_the_next_request_gets_the_penalty():
    p, router, looper = _pipeline()
    opened = await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r1")
    out = await collect_sse(p, opened)
    assert "stream_repeat_limit" in json.dumps(out)
    assert _count(router, "aborted") == 1
    assert router.runtimes[0].breaker.snapshot()["consecutive_failures"] == 0

    opened = await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r2")
    out = await collect_sse(p, opened)
    assert "A clear answer." in json.dumps(out)
    assert looper.penalties == [None, 0.7]
    assert _count(router, "remembered") == 1


async def test_not_streamed_loop_is_asked_again_at_once():
    p, router, looper = _pipeline()
    opened = await p.open(chat_req(PROMPT, stream=False), make_tenant(), "r1")
    resp = await p.collect(opened)
    assert resp.choices[0].message["content"] == "A clear answer."
    assert resp.choices[0].finish_reason == "stop"
    assert resp.gateway.upstream_calls == 2
    assert looper.penalties == [None, 0.7]
    assert _count(router, "retried") == 1


async def test_switched_off():
    p, router, looper = _pipeline(loop_retry=False)
    opened = await p.open(chat_req(PROMPT, stream=False), make_tenant(), "r1")
    resp = await p.collect(opened)
    assert resp.choices[0].finish_reason == "error"
    opened = await p.open(chat_req(PROMPT, stream=False), make_tenant(), "r2")
    await p.collect(opened)
    assert looper.penalties == [None, None]


async def test_retry_form_samples_reproducibly_and_respects_the_client():
    from gateway.router import with_loop_retry

    plain = chat_req(PROMPT)  # temperature 0
    out = with_loop_retry(plain, 0.7)
    assert out.temperature == 0.7 and out.model_extra["seed"] == 1
    assert plain.temperature == 0.0
    hot = chat_req(PROMPT, temperature=0.9)
    assert with_loop_retry(hot, 0.7) is hot
    seeded = chat_req(PROMPT)
    seeded.seed = 5
    assert with_loop_retry(seeded, 0.7).model_extra["seed"] == 5
