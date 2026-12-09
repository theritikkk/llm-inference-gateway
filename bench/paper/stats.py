"""Statistics for the paper-grade evaluation.

Everything here is deterministic given a seed, so a reported interval can be
reproduced exactly from the raw JSONL.

- wilson_ci:        confidence interval for a proportion (hit rate, false-hit rate)
- bootstrap_ci:     percentile bootstrap for any statistic (p50, p95, ratios)
- bootstrap_ratio_ci: paired bootstrap for a ratio of two statistics
- wilcoxon:         paired signed-rank test (latency of arm A vs arm B per prompt)
- mcnemar:          paired test on two binary outcomes (guards on vs off)
- holm:             Holm-Bonferroni step-down correction for many tests
- cohen_kappa:      agreement between two raters (judge vs human labels)
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

import numpy as np

DEFAULT_RESAMPLES = 10_000
DEFAULT_SEED = 20261210


def _z(confidence: float) -> float:
    from scipy.stats import norm

    return float(norm.ppf(1 - (1 - confidence) / 2))


def wilson_ci(successes: int, n: int, confidence: float = 0.95) -> tuple[float, float]:
    """Wilson score interval. Well behaved at 0 and n, unlike the normal one."""
    if n <= 0:
        return (0.0, 1.0)
    if not 0 <= successes <= n:
        raise ValueError("successes must be within [0, n]")
    z = _z(confidence)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile, the definition the benchmark reports use."""
    if len(values) == 0:
        raise ValueError("no values")
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return float(ordered[min(rank, len(ordered)) - 1])


def bootstrap_ci(
    values: Sequence[float],
    statistic: Callable[[np.ndarray], float],
    *,
    confidence: float = 0.95,
    resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> tuple[float, float, float]:
    """Percentile bootstrap. Returns (point estimate, low, high)."""
    data = np.asarray(values, dtype=float)
    if data.size == 0:
        raise ValueError("no values")
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, data.size, size=(resamples, data.size))
    stats = np.array([statistic(data[row]) for row in idx])
    alpha = (1 - confidence) / 2
    low, high = np.quantile(stats, [alpha, 1 - alpha])
    return (float(statistic(data)), float(low), float(high))


def bootstrap_ratio_ci(
    a: Sequence[float],
    b: Sequence[float],
    statistic: Callable[[np.ndarray], float] = np.median,
    *,
    paired: bool = False,
    confidence: float = 0.95,
    resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> tuple[float, float, float]:
    """CI for statistic(a) / statistic(b), e.g. p50 TTFT cache-off / cache-on.

    Paired resamples the same indices from both (per-prompt comparisons);
    unpaired resamples each arm independently.
    """
    xa, xb = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if xa.size == 0 or xb.size == 0:
        raise ValueError("no values")
    if paired and xa.size != xb.size:
        raise ValueError("paired samples must have equal length")
    rng = np.random.default_rng(seed)
    ratios = np.empty(resamples)
    for i in range(resamples):
        ia = rng.integers(0, xa.size, xa.size)
        ib = ia if paired else rng.integers(0, xb.size, xb.size)
        denom = statistic(xb[ib])
        ratios[i] = statistic(xa[ia]) / denom if denom else np.nan
    ratios = ratios[~np.isnan(ratios)]
    alpha = (1 - confidence) / 2
    low, high = np.quantile(ratios, [alpha, 1 - alpha])
    return (float(statistic(xa) / statistic(xb)), float(low), float(high))


def wilcoxon(a: Sequence[float], b: Sequence[float]) -> dict[str, float]:
    """Two-sided Wilcoxon signed-rank test on paired samples."""
    from scipy.stats import wilcoxon as _wilcoxon

    res = _wilcoxon(np.asarray(a, dtype=float), np.asarray(b, dtype=float))
    return {"statistic": float(res.statistic), "p_value": float(res.pvalue)}


def mcnemar(b: int, c: int, *, exact: bool | None = None) -> dict[str, float]:
    """McNemar's test from the two discordant counts.

    b: pairs where arm 1 succeeded and arm 2 failed; c: the reverse.
    Uses the exact binomial test when b + c < 25 (or when exact=True),
    otherwise the chi-square with continuity correction.
    """
    n = b + c
    if n == 0:
        return {"statistic": 0.0, "p_value": 1.0, "exact": 1.0}
    use_exact = n < 25 if exact is None else exact
    if use_exact:
        from scipy.stats import binomtest

        p = binomtest(min(b, c), n, 0.5).pvalue
        return {"statistic": float(min(b, c)), "p_value": float(p), "exact": 1.0}
    from scipy.stats import chi2

    stat = (abs(b - c) - 1) ** 2 / n
    return {"statistic": float(stat), "p_value": float(chi2.sf(stat, 1)), "exact": 0.0}


def holm(p_values: Sequence[float], alpha: float = 0.05) -> list[dict[str, float | bool]]:
    """Holm-Bonferroni. Returns adjusted p-values in the input order."""
    m = len(p_values)
    order = sorted(range(m), key=lambda i: p_values[i])
    adjusted = [0.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * p_values[i]))
        adjusted[i] = running
    return [{"p_adjusted": adjusted[i], "reject": adjusted[i] <= alpha} for i in range(m)]


def cohen_kappa(rater_a: Sequence[object], rater_b: Sequence[object]) -> float:
    """Cohen's kappa for two raters over the same items."""
    if len(rater_a) != len(rater_b) or not rater_a:
        raise ValueError("raters must label the same, non-empty set of items")
    labels = sorted({*rater_a, *rater_b}, key=str)
    n = len(rater_a)
    observed = sum(1 for x, y in zip(rater_a, rater_b, strict=True) if x == y) / n
    expected = sum(
        (sum(1 for x in rater_a if x == lab) / n) * (sum(1 for y in rater_b if y == lab) / n)
        for lab in labels
    )
    if expected == 1.0:
        return 1.0
    return (observed - expected) / (1 - expected)


def auroc(scores: Sequence[float], labels: Sequence[bool]) -> float:
    """Area under the ROC curve (Mann-Whitney form, ties count one half)."""
    from scipy.stats import rankdata

    s = np.asarray(scores, dtype=float)
    y = np.asarray(labels, dtype=bool)
    pos, neg = int(y.sum()), int((~y).sum())
    if pos == 0 or neg == 0:
        raise ValueError("need both classes")
    ranks = rankdata(s)
    return float((ranks[y].sum() - pos * (pos + 1) / 2) / (pos * neg))
