"""A blank answer (finish "stop", no text) is never passed on as a success.

Seen on falcon3 in Ollama: the template puts <|assistant|> straight after the
user's text, the model emits that stop word first on some prompts, and the
answer is empty. The gateway asks once more with a line break after the last
user message, remembers prompts that needed it, and fails a second blank.
"""

import pytest

from gateway.errors import NoBackendAvailable
from gateway.metrics import GatewayMetrics
from gateway.router import Router, is_blank, nudged
from gateway.schemas import ChatCompletionRequest
from gateway.upstream.base import UpstreamEvent
from tests.conftest import make_settings
from tests.test_router import backend

BLANK = [UpstreamEvent(delta={}, finish_reason="stop")]
OK = [UpstreamEvent(content="answer"), UpstreamEvent(finish_reason="stop")]


class TemplateQuirk:
    """Blank unless the last user message ends with a line break."""

    def __init__(self, always_blank=False):
        self.always_blank = always_blank
        self.seen: list[str] = []

    async def stream_chat(self, req, upstream_model):
        text = req.messages[-1].text()
        self.seen.append(text)
        script = BLANK if self.always_blank or not text.endswith("\n") else OK
        for item in script:
            yield item

    async def health(self):
        return True

    async def close(self):
        pass


def _req(content="What justifies fine-tuning?", role="user"):
    return ChatCompletionRequest(
        model="local",
        messages=[{"role": "system", "content": "Be concise."}, {"role": role, "content": content}],
        stream=True,
    )


def _router(*cfgs, **settings):
    r = Router(make_settings(backends=list(cfgs), **settings), GatewayMetrics(True))
    return r, {rt.cfg.name: rt for rt in r.runtimes}


def _count(r, backend_name, outcome):
    return r.metrics.blank_answers.labels(backend=backend_name, outcome=outcome)._value.get()


async def _text(handle):
    out = "".join([e.content or "" async for e in handle.events()])
    await handle.success()
    await handle.aclose()
    return out


def test_is_blank():
    assert is_blank(UpstreamEvent(finish_reason="stop"))
    assert not is_blank(UpstreamEvent(content="x", finish_reason="stop"))
    assert not is_blank(UpstreamEvent(delta={"tool_calls": [{"id": "1"}]}, finish_reason="stop"))
    # Cut off at the token limit before any text is a different problem.
    assert not is_blank(UpstreamEvent(finish_reason="length"))


def test_nudged_adds_one_line_break_and_leaves_the_original_alone():
    req = _req()
    out = nudged(req)
    assert out.messages[-1].content == "What justifies fine-tuning?\n"
    assert out.messages[0].content == "Be concise."
    assert req.messages[-1].content == "What justifies fine-tuning?"
    parts = ChatCompletionRequest(
        model="local",
        messages=[{"role": "user", "content": [{"type": "text", "text": "hi"}]}],
    )
    assert nudged(parts).messages[-1].content[0]["text"] == "hi\n"
    assert parts.messages[-1].content[0]["text"] == "hi"
    assert nudged(_req(role="assistant")) is None


async def test_blank_answer_is_retried_once_with_a_line_break():
    r, rts = _router(backend("a", 0, 0))
    quirk = rts["a"].adapter = TemplateQuirk()
    handle = await r.open(_req(), "local")
    assert await _text(handle) == "answer"
    assert quirk.seen == ["What justifies fine-tuning?", "What justifies fine-tuning?\n"]
    assert handle.blank_retries == 1
    assert _count(r, "a", "retried_ok") == 1
    assert rts["a"].admission.active == 0


async def test_a_prompt_that_needed_it_goes_straight_to_the_changed_form():
    r, rts = _router(backend("a", 0, 0))
    quirk = rts["a"].adapter = TemplateQuirk()
    await _text(await r.open(_req(), "local"))
    quirk.seen.clear()
    handle = await r.open(_req(), "local")
    assert await _text(handle) == "answer"
    assert quirk.seen == ["What justifies fine-tuning?\n"]  # one call, not two
    assert handle.blank_retries == 0
    assert _count(r, "a", "remembered_ok") == 1


async def test_a_second_blank_is_an_error_and_falls_over_without_opening_the_circuit():
    r, rts = _router(backend("a", 0, 0), backend("b", 1, 0))
    rts["a"].adapter = TemplateQuirk(always_blank=True)
    rts["b"].adapter = TemplateQuirk()
    handle = await r.open(_req(), "local")
    assert handle.backend == "b"
    assert handle.fallback_from == ["a:blank_answer"]
    assert await _text(handle) == "answer"
    assert _count(r, "a", "retried_blank") == 1
    assert rts["a"].breaker.snapshot()["consecutive_failures"] == 0
    assert rts["a"].admission.active == 0


async def test_blank_everywhere_is_a_clear_error():
    r, rts = _router(backend("a", 0, 0))
    rts["a"].adapter = TemplateQuirk(always_blank=True)
    with pytest.raises(NoBackendAvailable) as err:
        await r.open(_req(), "local")
    assert "blank_answer" in str(err.value)
    assert rts["a"].admission.active == 0


async def test_normal_answers_are_untouched():
    r, rts = _router(backend("a", 0, 0))
    quirk = rts["a"].adapter = TemplateQuirk()
    req = _req("ends with a line break already\n")
    handle = await r.open(req, "local")
    assert await _text(handle) == "answer"
    assert quirk.seen == ["ends with a line break already\n"]
    assert handle.blank_retries == 0
    assert _count(r, "a", "retried_ok") == 0


async def test_switched_off_passes_the_blank_through_as_before():
    r, rts = _router(backend("a", 0, 0), blank_answer_retry=False)
    quirk = rts["a"].adapter = TemplateQuirk()
    handle = await r.open(_req(), "local")
    assert await _text(handle) == ""
    assert len(quirk.seen) == 1


async def test_memo_is_bounded():
    r, rts = _router(backend("a", 0, 0), blank_answer_memo_size=2)
    rts["a"].adapter = TemplateQuirk()
    for q in ("one?", "two?", "three?"):
        await _text(await r.open(_req(q), "local"))
    assert len(r._blank_memo) == 2
