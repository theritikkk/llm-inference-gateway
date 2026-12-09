"""bench.paper.kind_probe: coalescing arithmetic and burst summary."""

import pytest

from bench.paper.kind_probe import coalescing_efficiency, summarize_bursts


def test_efficiency():
    assert coalescing_efficiency(16, 1) == 1.0
    assert coalescing_efficiency(16, 16) == 0.0
    assert coalescing_efficiency(5, 3) == pytest.approx(0.5)
    assert coalescing_efficiency(1, 1) == 1.0
    assert coalescing_efficiency(4, 9) == 0.0  # retries can exceed n; clamp


def test_summarize_bursts():
    bursts = [{"n": 16, "upstream_calls": c, "non_200": 0} for c in (1, 1, 2, 1)]
    s = summarize_bursts(bursts)
    assert s["bursts"] == 4 and s["n_per_burst"] == 16
    assert s["upstream_calls_mean"] == 1.25 and s["upstream_calls_max"] == 2
    assert s["single_call_bursts"] == 3
    assert s["efficiency_mean"] == pytest.approx((1 + 1 + 14 / 15 + 1) / 4)
    lo, hi = s["efficiency_ci"]
    assert lo <= s["efficiency_mean"] <= hi
