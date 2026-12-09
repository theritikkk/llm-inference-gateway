"""bench.paper.models_aggregate over synthetic repetitions."""

import pytest

from bench.paper.models_aggregate import aggregate


def phase(hit_rate, hits, wrong, wall, p50=100.0):
    lat = {"p50": p50, "p95": p50 * 2, "n": 10}
    return {
        "hit_rate": hit_rate,
        "hits": hits,
        "wrong_group_hits": wrong,
        "wall_s": wall,
        "upstream_calls": 10,
        "errors": 0,
        "ttft_ms": {"all": lat, "hit": lat, "miss": lat},
    }


def run(rep_hit):
    return {
        "phases": {
            "cache_off": phase(0.0, 0, 0, 100.0),
            "cold": phase(0.1, 16, 1, 90.0),
            "repeat": phase(rep_hit, 80, 2, 50.0),
        }
    }


def test_aggregate_means_cis_and_pooled_wrong_hits():
    a = aggregate([run(0.5), run(0.6), run(0.7)])
    assert a["reps"] == 3
    rep = a["repeat"]
    assert rep["hit_rate"]["mean"] == pytest.approx(0.6)
    lo, hi = rep["hit_rate"]["ci"]
    assert 0.5 <= lo <= 0.6 <= hi <= 0.7
    assert rep["wrong_hits"] == 6 and rep["hits"] == 240
    assert rep["wrong_hit_rate"] == pytest.approx(0.025)
    assert a["repeat_wall_speedup"]["mean"] == pytest.approx(2.0)


def test_single_rep_has_no_ci():
    a = aggregate([run(0.5)])
    assert a["repeat"]["hit_rate"] == {"mean": 0.5, "ci": None, "n": 1}
