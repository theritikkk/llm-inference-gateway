"""bench.paper.faults: SSE parsing and the failure-contract checks."""

from __future__ import annotations

import json

from bench.paper.faults import Req, ok, parse_sse, recovery_time, scenarios, summarize, violations


def chunk(text: str) -> str:
    return "data: " + json.dumps({"choices": [{"delta": {"content": text}}]}) + "\n\n"


def test_parse_complete_stream():
    p = parse_sse(chunk("Hel") + chunk("lo") + "data: [DONE]\n\n")
    assert p == {
        "frames": 2,
        "content": "Hello",
        "saw_error_event": False,
        "saw_done": True,
        "done_after_error": False,
    }


def test_parse_midstream_error_then_done():
    raw = (
        chunk("partial")
        + 'event: error\ndata: {"error": {"message": "idle"}}\n\n'
        + "data: [DONE]\n\n"
    )
    p = parse_sse(raw)
    assert p["content"] == "partial"
    assert p["saw_error_event"] and p["saw_done"] and p["done_after_error"]


def r(**kw) -> Req:
    base = dict(
        scenario="s", window="fault", t_start=0.0, t_end=1.0, status=200, content="x", saw_done=True
    )
    base.update(kw)
    return Req(**base)


def test_violations():
    assert violations(r(), False) == []
    assert violations(r(saw_done=False), False) == ["C1_200_without_done"]
    assert violations(r(content=""), False) == ["C1_200_silent"]
    assert violations(r(content="", saw_error_event=True, done_after_error=True), False) == []
    assert violations(r(saw_error_event=True, done_after_error=False), False) == [
        "C2_error_without_done"
    ]
    assert violations(r(status=503, saw_done=False), False) == ["C4_503_with_backend_available"]
    assert violations(r(status=503, saw_done=False), True) == []
    assert violations(r(status=429, saw_done=False), False) == []


def test_ok_and_recovery_time():
    assert ok(r()) and not ok(r(saw_error_event=True)) and not ok(r(status=502))
    reqs = [r(t_start=10 + i, t_end=11 + i, status=502 if i < 3 else 200) for i in range(10)]
    assert recovery_time(reqs, cleared_at=10, k=5) == 4.0  # first good request ends at 14
    assert recovery_time(reqs[:4], cleared_at=10, k=5) is None
    # Cache hits (pooled prompts) do not count as recovery.
    cached = [r(t_start=10 + i, t_end=10.1 + i, pooled=True) for i in range(10)]
    assert recovery_time(cached + reqs, cleared_at=10, k=5) == 4.0


def test_summarize_counts_violations_and_cached_truncations():
    reqs = [r(), r(window="recover"), r(status=503, saw_done=False)]
    checks = [{"served_truncated_from_cache": True}, {"served_truncated_from_cache": False}]
    s = summarize("x", reqs, False, cleared_at=0.5, truncation_checks=checks)
    assert s["violations"] == {"C4_503_with_backend_available": 1, "C3_truncated_answer_cached": 1}
    assert s["fault"]["requests"] == 2 and s["fault"]["availability"] == 0.5
    # 503 is the contract when no backend is left, but only inside the fault window.
    assert summarize("x", reqs, True, 0.5, [])["violations"] == {}


def test_scenario_catalogue():
    names = [s.name for s in scenarios()]
    assert names[0] == "baseline"
    assert {
        "redis_down",
        "redis_latency_5s",
        "embedder_slow_1s",
        "upstream_stall_midstream",
        "all_backends_down",
    } <= set(names)
    assert [s.name for s in scenarios() if s.no_backend_left] == ["all_backends_down"]
