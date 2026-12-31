"""The gateway spots a repetition loop in the streamed text itself (most loops
are not stopped by the backend and run on to max_tokens)."""

import json

from gateway.errors import UpstreamError
from gateway.loops import LoopWatch, asked_for, find_loop
from gateway.upstream.base import UpstreamEvent
from tests.conftest import chat_req, collect_sse, make_tenant
from tests.test_repeat_loop import PROMPT, _count, _pipeline

LOOP = "Rejection " + "rejection " * 60
NORMAL = (
    "Rejecting work early keeps latency bounded. A queue that grows without limit "
    "makes every request wait longer, and clients time out and retry, which adds "
    "even more load. Shedding load at the door keeps the requests that are admitted "
    "fast, gives clients a clear signal to back off, and protects memory. "
) * 3


def test_finds_a_word_loop():
    loop = find_loop(LOOP)
    assert loop is not None and loop.unit == "rejection " and loop.repeats >= 8


def test_finds_a_sentence_loop():
    text = "Intro. " + "The cache stores the answer for later use. " * 12
    loop = find_loop(text)
    assert loop is not None and "cache stores" in loop.unit


def test_normal_prose_is_not_a_loop():
    # Repeated paragraphs three times is not 8 back-to-back copies.
    assert find_loop(NORMAL) is None
    assert find_loop("word " * 20) is None  # 100 characters: too short to matter


def test_rules_and_blank_lines_do_not_count():
    assert find_loop("-" * 1000) is None
    assert find_loop("text\n" + "\n" * 600) is None


def test_asked_for_repetition_is_allowed():
    loop = find_loop("hello " * 80)
    assert loop is not None
    assert asked_for(loop, "Write hello 80 times.")
    assert asked_for(loop, "Please repeat the word hello.")
    assert not asked_for(loop, "Say something about greetings.")  # not asked
    assert not asked_for(loop, "Write a poem 80 times.")  # piece not in the prompt


def test_watch_checks_as_text_arrives():
    w = LoopWatch(PROMPT, every=32)
    found = None
    for _ in range(100):
        found = found or w.feed("rejection ")
    assert found is not None
    w2 = LoopWatch(PROMPT, every=32)
    assert all(w2.feed(NORMAL[i : i + 10]) is None for i in range(0, len(NORMAL), 10))


class EndlessLooper:
    """Never stops by itself: repeats a word until max_tokens, like most loops."""

    def __init__(self):
        self.sent = 0
        self.temperatures: list[float | None] = []

    async def stream_chat(self, req, upstream_model):
        self.temperatures.append(req.temperature or None)
        if req.temperature:
            yield UpstreamEvent(delta={"content": "A clear answer."}, content="A clear answer.")
            yield UpstreamEvent(finish_reason="stop")
            return
        for _ in range(500):
            self.sent += 1
            yield UpstreamEvent(delta={"content": "rejection "}, content="rejection ")
        yield UpstreamEvent(finish_reason="length")

    async def health(self):
        return True

    async def close(self):
        pass


def _endless(**settings):
    p, router, _ = _pipeline(**settings)
    looper = router.runtimes[0].adapter = EndlessLooper()
    return p, router, looper


async def test_gateway_stops_a_loop_the_backend_does_not():
    p, router, looper = _endless()
    opened = await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r1")
    out = await collect_sse(p, opened)
    assert "stream_repeat_limit" in json.dumps(out)
    assert looper.sent < 100  # stopped early, not 500 tokens
    assert _count(router, "detected") == 1
    assert router.runtimes[0].breaker.snapshot()["consecutive_failures"] == 0
    # remembered: the next identical request is sampled and answered
    opened = await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r2")
    assert "A clear answer." in json.dumps(await collect_sse(p, opened))


async def test_not_streamed_detected_loop_is_retried():
    p, router, looper = _endless()
    resp = await p.collect(await p.open(chat_req(PROMPT, stream=False), make_tenant(), "r1"))
    assert resp.choices[0].message["content"] == "A clear answer."
    assert resp.gateway.upstream_calls == 2


async def test_client_can_turn_the_check_off():
    p, router, looper = _endless()
    opened = await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r1", loop_check=False)
    out = await collect_sse(p, opened)
    assert "stream_repeat_limit" not in json.dumps(out)
    assert looper.sent == 500


async def test_switched_off_by_setting():
    p, router, looper = _endless(loop_detect=False)
    opened = await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r1")
    await collect_sse(p, opened)
    assert looper.sent == 500


async def test_retry_budget_limits_extra_calls():
    # Budget 0: only the one always-allowed retry in the window.
    p, router, looper = _endless(loop_retry_budget=0.0)
    prompts = [PROMPT, PROMPT + " Explain.", PROMPT + " Briefly."]
    calls = []
    for i, text in enumerate(prompts):
        resp = await p.collect(
            await p.open(chat_req(text, stream=False), make_tenant(), f"r{i}", bypass_cache=True)
        )
        calls.append(resp.gateway.upstream_calls)
    assert calls[0] == 2
    assert calls[1:] == [1, 1]
    assert _count(router, "over_budget") == 2


def test_upstream_error_kind_is_shared():
    # The detected loop is reported exactly like Ollama's own abort.
    assert UpstreamError("x", kind="repeat_limit").kind == "repeat_limit"


class StubbornLooper(EndlessLooper):
    """Loops at temperature 0 and 0.7; answers only at 1.0."""

    async def stream_chat(self, req, upstream_model):
        if req.temperature and req.temperature < 1.0:
            req = req.model_copy(update={"temperature": 0.0})
            self.temperatures.append(0.7)
            async for e in super().stream_chat(req, upstream_model):
                yield e
            return
        async for e in super().stream_chat(req, upstream_model):
            yield e


async def test_a_prompt_that_loops_again_is_tried_hotter_next_time():
    p, router, _ = _pipeline()
    looper = router.runtimes[0].adapter = StubbornLooper()
    for i in range(3):
        opened = await p.open(chat_req(PROMPT, stream=True), make_tenant(), f"r{i}")
        out = json.dumps(await collect_sse(p, opened))
    assert "A clear answer." in out  # the third request, at 1.0
    assert looper.temperatures[-1] == 1.0
    assert _count(router, "penalised_again") == 1


async def test_budget_is_per_tenant():
    p, router, looper = _endless(loop_retry_budget=0.0)
    a, b = make_tenant(), make_tenant()
    b.tenant = "other"
    r1 = await p.collect(await p.open(chat_req(PROMPT, stream=False), a, "r1", bypass_cache=True))
    r2 = await p.collect(
        await p.open(chat_req(PROMPT + " Really?", stream=False), a, "r2", bypass_cache=True)
    )
    r3 = await p.collect(
        await p.open(chat_req(PROMPT + " Why?", stream=False), b, "r3", bypass_cache=True)
    )
    assert [r1.gateway.upstream_calls, r2.gateway.upstream_calls, r3.gateway.upstream_calls] == [
        2,
        1,
        2,
    ]


async def test_remembered_prompt_expires():
    p, router, looper = _endless(loop_memo_ttl_s=0.0)
    await collect_sse(p, await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r1"))
    out = await collect_sse(p, await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r2"))
    assert "A clear answer." not in json.dumps(out)  # forgotten: greedy again
    assert looper.temperatures == [None, None]


def test_loop_heartbeat_marks_a_model_degraded_and_clears_it():
    _, router, _ = _endless(loop_health_window=20, loop_health_alert=0.2)
    g = router.metrics.loop_degraded.labels(backend="a", model="m")
    for i in range(20):
        router.loop_health("a", "m", looped=i % 4 == 0)  # 25 %
    assert g._value.get() == 1
    for _ in range(20):
        router.loop_health("a", "m", looped=False)
    assert g._value.get() == 0


def test_log_hashes_compare_but_hide_the_text():
    _, router, _ = _endless()
    a, b = router.fingerprint("rejection "), router.fingerprint("rejection ")
    assert a == b and "rejection" not in a and len(a) == 16
    assert router.fingerprint("other ") != a
    _, router2, _ = _endless()
    assert router2.fingerprint("rejection ") != a  # another key: guessed text cannot be checked


class FakeRedis:
    def __init__(self, fail=False):
        self.data, self.fail = {}, fail

    async def get(self, k):
        if self.fail:
            raise ConnectionError("down")
        return self.data.get(k)

    async def set(self, k, v, ex=None, nx=False):
        if self.fail:
            raise ConnectionError("down")
        if nx and k in self.data:
            return False
        self.data[k] = str(v).encode()
        return True


async def test_loop_marker_is_shared_through_redis():
    import asyncio

    redis = FakeRedis()
    p1, r1, _ = _endless()
    r1.loop_store = redis
    await collect_sse(p1, await p1.open(chat_req(PROMPT, stream=True), make_tenant(), "r1"))
    await asyncio.sleep(0)  # the marker is written in the background
    await asyncio.sleep(0)
    markers = [k for k in redis.data if k != "gw:loop:hashkey"]
    assert len(markers) == 1 and PROMPT not in markers[0]
    # another gateway copy, same Redis: the first request is already sampled
    p2, r2, looper2 = _endless()
    r2.loop_store = redis
    out = await collect_sse(p2, await p2.open(chat_req(PROMPT, stream=True), make_tenant(), "r2"))
    assert "A clear answer." in json.dumps(out)
    assert looper2.temperatures == [0.7]


async def test_redis_down_falls_back_to_memory():
    p, router, looper = _endless()
    router.loop_store = FakeRedis(fail=True)
    await collect_sse(p, await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r1"))
    out = await collect_sse(p, await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r2"))
    assert "A clear answer." in json.dumps(out)  # remembered in memory
    assert router.metrics.loop_store_errors.labels(op="get")._value.get() >= 1


async def test_markers_missed_while_redis_was_down_are_sent_later():
    import asyncio

    redis = FakeRedis(fail=True)
    p, router, _ = _endless()
    router.loop_store = redis
    await collect_sse(p, await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r1"))
    for _ in range(3):
        await asyncio.sleep(0)
    assert router._loop_outbox  # kept for later
    redis.fail = False
    await collect_sse(p, await p.open(chat_req(PROMPT, stream=True), make_tenant(), "r2"))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not router._loop_outbox
    assert [k for k in redis.data if k != "gw:loop:hashkey"]


def test_numbered_list_repeating_one_item_is_a_loop():
    item = (
        "{n}. **Rate Limiting for External Services**: Limit the number of external "
        "services that can be accessed to prevent injection attacks.\n\n"
    )
    text = "Here are some tips.\n\n" + "".join(item.format(n=n) for n in range(1, 40))
    found = find_loop(text)
    assert found is not None and found.repeats >= 5


def test_numbered_list_of_different_items_is_not_a_loop():
    topics = [
        "Validate input before it reaches the database layer",
        "Rotate keys on a schedule and after every incident",
        "Log the request id with every error you return",
        "Prefer short timeouts on calls to other services",
        "Cap the size of request bodies at the edge proxy",
        "Keep secrets out of environment dumps and crash logs",
        "Give each tenant its own rate limit and quota",
        "Return the same error shape from every endpoint",
        "Test the restore path, not only the backup job",
        "Alert on the error budget rather than on single errors",
    ]
    text = "".join(
        f"{n}. **Tip**: {t}, so that problems show early.\n\n" for n, t in enumerate(topics, 1)
    )
    assert find_loop(text) is None
