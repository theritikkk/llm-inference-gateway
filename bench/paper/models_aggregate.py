"""Aggregate repeated real-model runs: per model and phase, mean and 95% CI.

    python -m bench.paper.models_aggregate bench/results/paper/models

Across repetitions: bootstrap CI of the mean (seeded). Wrong hits are pooled
over repetitions and reported as a rate of served hits with a Wilson interval.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

from bench.paper import stats

PHASES = ("cache_off", "cold", "repeat")


def _mean_ci(values: list[float]) -> dict[str, Any]:
    vals = [v for v in values if v is not None]
    if not vals:
        return {"mean": None, "ci": None, "n": 0}
    if len(vals) == 1:
        return {"mean": vals[0], "ci": None, "n": 1}
    point, lo, hi = stats.bootstrap_ci(vals, lambda a: float(np.mean(a)), resamples=10_000)
    return {"mean": point, "ci": [lo, hi], "n": len(vals)}


def aggregate(runs: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"reps": len(runs)}
    for phase in PHASES:
        ps = [r["phases"][phase] for r in runs if phase in r["phases"]]
        hits = sum(p["hits"] for p in ps)
        wrong = sum(p["wrong_group_hits"] for p in ps)
        out[phase] = {
            "hit_rate": _mean_ci([p["hit_rate"] for p in ps]),
            "ttft_p50_ms": _mean_ci([p["ttft_ms"]["all"]["p50"] for p in ps]),
            "ttft_p95_ms": _mean_ci([p["ttft_ms"]["all"]["p95"] for p in ps]),
            "ttft_hit_p50_ms": _mean_ci([p["ttft_ms"]["hit"]["p50"] for p in ps]),
            "ttft_miss_p50_ms": _mean_ci([p["ttft_ms"]["miss"]["p50"] for p in ps]),
            "wall_s": _mean_ci([p["wall_s"] for p in ps]),
            "upstream_calls": _mean_ci([p["upstream_calls"] for p in ps]),
            "errors": sum(p["errors"] for p in ps),
            "wrong_hits": wrong,
            "hits": hits,
            "wrong_hit_rate": wrong / hits if hits else None,
            "wrong_hit_ci": list(stats.wilson_ci(wrong, hits)) if hits else None,
        }
    speedups = [
        r["phases"]["cache_off"]["wall_s"] / r["phases"]["repeat"]["wall_s"]
        for r in runs
        if r["phases"].get("repeat", {}).get("wall_s")
    ]
    out["repeat_wall_speedup"] = _mean_ci(speedups)
    return out


def main(root: str) -> int:
    base = Path(root)
    result = {}
    for model_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        runs = [json.loads(f.read_text()) for f in sorted(model_dir.glob("rep*/real_model.json"))]
        if runs:
            result[model_dir.name] = aggregate(runs)
    (base / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
