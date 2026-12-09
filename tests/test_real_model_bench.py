"""bench.real_model: hit attribution, summary counts and the report."""

from __future__ import annotations

from bench.real_model import Result, attribute, load_corpus, summarize, write_report


def _r(pid, group, cache, content, **kw) -> Result:
    kind = kw.pop("kind", "canonical")
    return Result(
        prompt_id=pid,
        group=group,
        kind=kind,
        status=kw.pop("status", 200),
        cache=cache,
        content=content,
        finish_reason=kw.pop("finish_reason", "stop"),
        upstream_calls=kw.pop("upstream_calls", 1 if cache == "miss" else 0),
        ttft_ms=kw.pop("ttft_ms", 10.0),
        e2e_ms=kw.pop("e2e_ms", 20.0),
        **kw,
    )


def test_attribute_maps_hits_to_the_storing_miss():
    results = [
        _r("g01-c", "g01", "miss", "answer one"),
        _r("g02-c", "g02", "miss", "answer two"),
        _r("g01-p1", "g01", "hit", "answer one", kind="paraphrase"),
        _r("g03-c", "g03", "hit", "answer two"),
        _r("g04-c", "g04", "hit", "never stored"),
    ]
    stored: dict[str, str] = {}
    attribute(results, stored)
    assert stored == {"answer one": "g01", "answer two": "g02"}
    assert [r.source_group for r in results[2:]] == ["g01", "g02", None]


def test_attribute_ignores_truncated_or_errored_misses():
    results = [
        _r("g01-c", "g01", "miss", "partial", finish_reason="error"),
        _r("g01-p1", "g01", "hit", "partial"),
    ]
    attribute(results, {})
    assert results[1].source_group is None


def test_summarize_counts():
    results = [
        _r("g01-c", "g01", "miss", "A"),
        _r("g01-p1", "g01", "hit", "A", kind="paraphrase", group_seen=True, reason="semantic"),
        _r("g01-p2", "g01", "miss", "A2", kind="paraphrase", group_seen=True),
        _r("g02-c", "g02", "hit", "A", reason="semantic", similarity=0.88),
        _r("g03-c", "g03", "hit", "unknown", reason="exact"),
    ]
    attribute(results, {})
    s = summarize(results, wall_s=1.234)
    assert s["requests"] == 5 and s["ok"] == 5 and s["errors"] == 0
    assert s["hits"] == 3
    assert s["hit_rate"] == 0.6
    assert s["wrong_group_hits"] == 1
    assert s["wrong_examples"] == [
        {"prompt_id": "g02-c", "group": "g02", "matched": "g01", "similarity": 0.88}
    ]
    assert s["unattributed_hits"] == 1
    assert s["seen_group_paraphrase_hits"] == 1
    assert s["seen_group_paraphrases"] == 2
    assert s["upstream_calls"] == 2
    assert s["hit_reasons"] == {"semantic": 2, "exact": 1}
    assert s["wall_s"] == 1.23


def test_errors_are_counted_and_report_renders(tmp_path):
    ok = [_r("g01-c", "g01", "miss", "A")]
    failed = [_r("g02-c", "g02", "", "", status=502, error="upstream 502")]
    phase = summarize(ok + failed, wall_s=2.0)
    assert phase["errors"] == 1
    assert phase["error_examples"] == ["upstream 502"]
    meta = {
        "timestamp": "2026-12-09T00:00:00Z",
        "machine": "test",
        "backend": "ollama",
        "upstream_model": "gemma3:4b",
        "gateway": {"threshold": 0.84, "embedder": "fastembed:x:384:v1", "lookup_budget_ms": 500},
        "requests": 2,
        "groups": 2,
        "concurrency": 1,
        "max_tokens": 64,
    }
    out = tmp_path / "real_model.md"
    write_report(out, meta, {"cache_off": phase, "cold": phase, "repeat": phase})
    text = out.read_text()
    assert "| cache_off |" in text
    assert "| cold |" in text and "| repeat |" in text
    assert "gemma3:4b" in text


def test_load_corpus():
    three = load_corpus(3)
    assert len({r["group"] for r in three}) == 3
    assert len(load_corpus(None)) == 160
