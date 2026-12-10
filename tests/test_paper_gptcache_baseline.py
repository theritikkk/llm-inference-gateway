"""bench.paper.gptcache_baseline: the score mapping (GPTCache itself is not
installed in the main environment; its put/get path is checked by the harness)."""

import math

import pytest

from bench.paper.gptcache_baseline import GPTCACHE_DEFAULT_THRESHOLD, distance_score


@pytest.mark.parametrize("cos", [1.0, 0.9, 0.6, 0.0, -1.0])
def test_distance_score_is_half_plus_half_cosine(cos):
    sq = 2 - 2 * cos  # squared L2 between unit vectors
    assert distance_score(sq) == pytest.approx(0.5 + 0.5 * cos)


def test_default_threshold_is_cosine_point_six():
    assert distance_score(2 - 2 * 0.6) == pytest.approx(GPTCACHE_DEFAULT_THRESHOLD)


def test_distance_is_clipped_to_range():
    assert distance_score(-1.0) == 1.0
    assert distance_score(10.0) == 0.0
    assert not math.isnan(distance_score(4.0))
