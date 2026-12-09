"""bench.paper.zipf: Zipf math, mock calibration and the k6 summary."""

from __future__ import annotations

import json

import pytest

from bench.paper.zipf import calibrate, expected_hit_ceiling, summarize_run, zipf_probs


def test_zipf_probs():
    p = zipf_probs(3, 1.0)
    assert sum(p) == pytest.approx(1.0)
    assert p[0] == pytest.approx(1 / (1 + 1 / 2 + 1 / 3))
    assert p[0] > p[1] > p[2]
    assert zipf_probs(4, 0.0) == pytest.approx([0.25] * 4)


def test_hit_ceiling_grows_with_skew():
    lo, hi = expected_hit_ceiling(2000, 0.8, 600), expected_hit_ceiling(2000, 1.2, 600)
    assert 0 < lo < hi < 1
    assert expected_hit_ceiling(1, 1.0, 100) == pytest.approx(0.99)


def test_calibrate_uses_cache_off_rows(tmp_path):
    rows = [
        {
            "phase": "cache_off",
            "cache": "bypass",
            "status": 200,
            "ttft_ms": 400,
            "e2e_ms": 2400,
            "completion_tokens": 40,
        },
        {
            "phase": "cache_off",
            "cache": "bypass",
            "status": 200,
            "ttft_ms": 600,
            "e2e_ms": 4600,
            "completion_tokens": 40,
        },
        {
            "phase": "repeat",
            "cache": "hit",
            "status": 200,
            "ttft_ms": 5,
            "e2e_ms": 6,
            "completion_tokens": 40,
        },
        {"phase": "cache_off", "cache": "bypass", "status": 502, "ttft_ms": None, "e2e_ms": None},
    ]
    f = tmp_path / "r.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows))
    c = calibrate(f)
    assert c["n"] == 2
    assert c["ttft_ms"] == 500
    assert c["tokens_per_sec"] == pytest.approx(15.0)  # median of 20 and 10


def test_summarize_run():
    k6 = {
        "metrics": {
            "cache_hit": {"values": {"count": 60}},
            "cache_miss": {"values": {"count": 38}},
            "cache_other": {"values": {"count": 2}},
            "http_req_failed": {"values": {"rate": 0.0}},
            "http_req_waiting": {"values": {"p(50)": 5.0, "p(95)": 900.0, "p(99)": 1200.0}},
            "ttft_hit": {"values": {"p(50)": 3.0, "p(95)": 9.0, "p(99)": 12.0}},
        }
    }
    s = summarize_run(k6, upstream_delta=40)
    assert s["requests"] == 100 and s["hit_rate"] == 0.6
    assert s["hit_rate_ci"][0] < 0.6 < s["hit_rate_ci"][1]
    assert s["upstream_saved_per_1000"] == 600.0
    assert s["ttft_ms"]["hit"]["p50"] == 3.0
    assert s["ttft_ms"]["miss"]["p50"] is None
    assert summarize_run(k6, None)["upstream_calls"] == 0.0
