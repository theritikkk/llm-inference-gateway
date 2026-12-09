"""Phase 6 helpers: the prompt pool, mock calibration and the k6 summary.

python -m bench.paper.zipf prep --out .local/paper/qqp_prompts.json
python -m bench.paper.zipf calibrate bench/results/real_model/real_model_requests.jsonl
python -m bench.paper.zipf summarize <run dir>
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from pathlib import Path
from typing import Any

from bench.paper import stats


def zipf_probs(n: int, s: float) -> list[float]:
    w = [1 / (r**s) for r in range(1, n + 1)]
    total = sum(w)
    return [x / total for x in w]


def expected_hit_ceiling(n: int, s: float, requests: int) -> float:
    """Upper bound on the exact-repeat hit rate: 1 - E[distinct prompts]/requests.

    Every first occurrence of a prompt must miss; every repeat can hit. A
    semantic cache can beat it only by serving paraphrases of other prompts.
    """
    p = zipf_probs(n, s)
    distinct = sum(1 - (1 - pi) ** requests for pi in p)
    return 1 - distinct / requests


def prep_prompts(n: int, seed: int) -> list[str]:
    from datasets import load_dataset

    ds = load_dataset("nyu-mll/glue", "qqp", split="train")
    seen: set[str] = set()
    pool: list[str] = []
    for row in ds:
        for q in (row["question1"], row["question2"]):
            q = " ".join(q.split())
            if 20 <= len(q) <= 200 and q.lower() not in seen:
                seen.add(q.lower())
                pool.append(q)
    rng = random.Random(seed)
    return rng.sample(pool, n)


def calibrate(requests_jsonl: Path) -> dict[str, float]:
    """Mock TTFT and decode speed from the real-model run's cache_off arm."""
    ttft, tps = [], []
    for line in requests_jsonl.read_text().splitlines():
        r = json.loads(line)
        if r.get("phase") not in (None, "cache_off") or r.get("cache") not in ("bypass", None):
            continue
        if r.get("status") != 200 or r.get("ttft_ms") is None or r.get("e2e_ms") is None:
            continue
        ttft.append(r["ttft_ms"])
        decode_s = (r["e2e_ms"] - r["ttft_ms"]) / 1000
        if r.get("completion_tokens") and decode_s > 0:
            tps.append(r["completion_tokens"] / decode_s)
    if not ttft or not tps:
        raise ValueError("no usable cache_off rows")
    return {
        "ttft_ms": round(statistics.median(ttft), 1),
        "ttft_jitter_ms": round(statistics.pstdev(ttft), 1),
        "tokens_per_sec": round(statistics.median(tps), 2),
        "n": len(ttft),
    }


def summarize_run(k6_summary: dict[str, Any], upstream_delta: float | None) -> dict[str, Any]:
    m = k6_summary["metrics"]

    def count(name: str) -> int:
        return int(m.get(name, {}).get("values", {}).get("count", 0))

    def trend(name: str) -> dict[str, float | None]:
        v = m.get(name, {}).get("values", {})
        return {"p50": v.get("p(50)"), "p95": v.get("p(95)"), "p99": v.get("p(99)")}

    hits, misses, other = count("cache_hit"), count("cache_miss"), count("cache_other")
    total = hits + misses + other
    upstream = upstream_delta if upstream_delta is not None else float(count("upstream_calls"))
    return {
        "requests": total,
        "hits": hits,
        "misses": misses,
        "other": other,
        "hit_rate": hits / total if total else None,
        "hit_rate_ci": list(stats.wilson_ci(hits, total)) if total else None,
        "failed_rate": m.get("http_req_failed", {}).get("values", {}).get("rate"),
        "ttft_ms": {
            "all": trend("http_req_waiting"),
            "hit": trend("ttft_hit"),
            "miss": trend("ttft_miss"),
        },
        "upstream_calls": upstream,
        "upstream_saved_per_1000": round(1000 * (1 - upstream / total), 1) if total else None,
        "dropped_iterations": count("dropped_iterations"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prep")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--n", type=int, default=2000)
    p.add_argument("--seed", type=int, default=stats.DEFAULT_SEED)
    c = sub.add_parser("calibrate")
    c.add_argument("requests_jsonl", type=Path)
    sm = sub.add_parser("summarize")
    sm.add_argument("run_dir", type=Path)
    sm.add_argument("--upstream-delta", type=float, default=None)
    args = ap.parse_args()
    if args.cmd == "prep":
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(prep_prompts(args.n, args.seed)))
        print(f"wrote {args.n} prompts to {args.out}")
    elif args.cmd == "calibrate":
        print(json.dumps(calibrate(args.requests_jsonl)))
    else:
        k6 = json.loads((args.run_dir / "k6_summary.json").read_text())
        out = summarize_run(k6, args.upstream_delta)
        (args.run_dir / "summary.json").write_text(json.dumps(out, indent=2) + "\n")
        print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
