"""bench.paper.stats against textbook values."""

from __future__ import annotations

import numpy as np
import pytest

from bench.paper import stats


def test_wilson_known_values():
    lo, hi = stats.wilson_ci(0, 10)
    assert lo == 0.0
    assert hi == pytest.approx(0.2775, abs=1e-4)
    lo, hi = stats.wilson_ci(5, 10)
    assert (lo, hi) == pytest.approx((0.2366, 0.7634), abs=1e-4)
    lo, hi = stats.wilson_ci(81, 263)  # Wilson (1927)-style example, cross-checked
    assert lo == pytest.approx(0.2553, abs=1e-3)
    assert hi == pytest.approx(0.3662, abs=1e-3)
    assert stats.wilson_ci(0, 0) == (0.0, 1.0)
    with pytest.raises(ValueError):
        stats.wilson_ci(11, 10)


def test_percentile_is_nearest_rank():
    vals = [15, 20, 35, 40, 50]
    assert stats.percentile(vals, 30) == 20
    assert stats.percentile(vals, 40) == 20
    assert stats.percentile(vals, 50) == 35
    assert stats.percentile(vals, 100) == 50


def test_bootstrap_is_seeded_and_brackets_the_estimate():
    rng = np.random.default_rng(1)
    data = rng.normal(100, 10, 400)
    a = stats.bootstrap_ci(data, np.median, resamples=2000, seed=7)
    b = stats.bootstrap_ci(data, np.median, resamples=2000, seed=7)
    assert a == b
    point, lo, hi = a
    assert lo < point < hi
    assert 97 < lo and hi < 103  # SE of the median here is ~0.63


def test_bootstrap_ratio_ci_paired_and_unpaired():
    a = np.full(50, 10.0) + np.linspace(0, 1, 50)
    b = a / 2
    point, lo, hi = stats.bootstrap_ratio_ci(a, b, paired=True, resamples=1000)
    assert point == pytest.approx(2.0)
    assert lo == pytest.approx(2.0) and hi == pytest.approx(2.0)
    point, lo, hi = stats.bootstrap_ratio_ci(a, b, paired=False, resamples=1000)
    assert lo < 2.0 < hi
    with pytest.raises(ValueError):
        stats.bootstrap_ratio_ci([1, 2], [1], paired=True)


def test_wilcoxon_detects_a_shift():
    rng = np.random.default_rng(3)
    a = rng.normal(0, 1, 60)
    assert stats.wilcoxon(a + 1.0, a + rng.normal(0, 0.1, 60))["p_value"] < 1e-6
    assert stats.wilcoxon(a, a + rng.normal(0, 0.1, 60))["p_value"] > 0.01


def test_mcnemar_exact_and_chi_square():
    exact = stats.mcnemar(10, 5)
    assert exact["exact"] == 1.0
    assert exact["p_value"] == pytest.approx(0.3018, abs=1e-4)
    chi = stats.mcnemar(30, 10)
    assert chi["exact"] == 0.0
    assert chi["statistic"] == pytest.approx(9.025)
    assert chi["p_value"] == pytest.approx(0.002663, abs=1e-5)
    assert stats.mcnemar(0, 0)["p_value"] == 1.0


def test_holm_step_down():
    out = stats.holm([0.01, 0.04, 0.03, 0.005])
    assert [o["p_adjusted"] for o in out] == pytest.approx([0.03, 0.06, 0.06, 0.02])
    assert [o["reject"] for o in out] == [True, False, False, True]


def test_cohen_kappa_textbook_example():
    # 50 items: yes/yes 20, yes/no 5, no/yes 10, no/no 15 -> kappa 0.4
    a = ["y"] * 25 + ["n"] * 25
    b = ["y"] * 20 + ["n"] * 5 + ["y"] * 10 + ["n"] * 15
    assert stats.cohen_kappa(a, b) == pytest.approx(0.4)
    assert stats.cohen_kappa(["x", "x"], ["x", "x"]) == 1.0
    with pytest.raises(ValueError):
        stats.cohen_kappa([], [])


def test_auroc():
    assert stats.auroc([0.1, 0.4, 0.35, 0.8], [False, False, True, True]) == 0.75
    assert stats.auroc([0.9, 0.1], [True, False]) == 1.0
    assert stats.auroc([0.5, 0.5], [True, False]) == 0.5
    with pytest.raises(ValueError):
        stats.auroc([0.1], [True])
