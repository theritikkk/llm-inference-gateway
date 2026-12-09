"""Phase 8: multi-replica behaviour on a real Kubernetes cluster (kind).

Runs from the host against the cluster's NodePorts: gateway-lb (no session
affinity, so kube-proxy spreads fresh connections across replicas) and
mock-admin (the upstream mock's call counter). Every request uses a new
connection so consecutive requests can land on different replicas.

  coalesce  N concurrent identical cold prompts; upstream calls per burst.
            1 call means the replicas coalesced through Redis single-flight.
  hitrate   corpus traffic with repeats; hit rate across replicas.
  steady    constant load for --duration seconds (the driver script kills a
            gateway pod part-way through); availability over time.

    python -m bench.paper.kind_probe coalesce --replicas 2 --out DIR
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from bench.paper import stats

KEY = "sk-dev-acme"
CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus.jsonl"


def coalescing_efficiency(n: int, upstream_calls: int) -> float:
    """1.0 when a burst of n identical requests cost one upstream call, 0.0 when n."""
    if n <= 1:
        return 1.0
    return max(0.0, min(1.0, (n - upstream_calls) / (n - 1)))


def summarize_bursts(bursts: list[dict[str, Any]]) -> dict[str, Any]:
    calls = [b["upstream_calls"] for b in bursts]
    n = bursts[0]["n"] if bursts else 0
    eff = [coalescing_efficiency(b["n"], b["upstream_calls"]) for b in bursts]
    single = sum(1 for c in calls if c == 1)
    return {
        "bursts": len(bursts),
        "n_per_burst": n,
        "upstream_calls_mean": sum(calls) / len(calls) if calls else None,
        "upstream_calls_max": max(calls) if calls else None,
        "efficiency_mean": sum(eff) / len(eff) if eff else None,
        "efficiency_ci": list(stats.bootstrap_ci(eff, lambda a: float(a.mean()), resamples=2000))[
            1:
        ]
        if len(eff) > 1
        else None,
        "single_call_bursts": single,
        "single_call_rate_ci": list(stats.wilson_ci(single, len(bursts))) if bursts else None,
        "non_200": sum(b["non_200"] for b in bursts),
    }


async def chat(base: str, prompt: str, tag: str) -> dict[str, Any]:
    body = {
        "model": "local",
        "stream": True,
        "temperature": 0,
        "max_tokens": 48,
        "messages": [
            {"role": "system", "content": f"kind probe {tag}"},
            {"role": "user", "content": prompt},
        ],
    }
    started = time.monotonic()
    # A client per request: no pooled connection pins requests to one replica.
    async with httpx.AsyncClient(
        timeout=120, limits=httpx.Limits(max_keepalive_connections=0)
    ) as c:
        try:
            async with c.stream(
                "POST",
                f"{base}/v1/chat/completions",
                json=body,
                headers={"authorization": f"Bearer {KEY}"},
            ) as r:
                text = "".join([t async for t in r.aiter_text()])
                return {
                    "t": started,
                    "status": r.status_code,
                    "cache": r.headers.get("x-gateway-cache", ""),
                    "done": "data: [DONE]" in text,
                    "error_event": "event: error" in text,
                    "ms": (time.monotonic() - started) * 1000,
                }
        except Exception as exc:
            return {
                "t": started,
                "status": 0,
                "cache": "",
                "done": False,
                "error_event": False,
                "error": str(exc),
                "ms": (time.monotonic() - started) * 1000,
            }


async def upstream_started(mock: str) -> int:
    async with httpx.AsyncClient(timeout=10) as c:
        return int((await c.get(f"{mock}/admin/config")).json()["stats"]["started"])


async def coalesce(args) -> dict[str, Any]:
    bursts = []
    for i in range(args.bursts):
        prompt = f"Explain consistent hashing in two sentences. ({uuid.uuid4().hex[:12]})"
        before = await upstream_started(args.mock)
        results = await asyncio.gather(
            *(chat(args.base, prompt, f"coalesce-{args.run}") for _ in range(args.n))
        )
        await asyncio.sleep(0.5)
        after = await upstream_started(args.mock)
        bursts.append(
            {
                "burst": i,
                "n": args.n,
                "upstream_calls": after - before,
                "non_200": sum(1 for r in results if r["status"] != 200),
                "cache": {
                    k: sum(1 for r in results if r["cache"] == k)
                    for k in {r["cache"] for r in results}
                },
            }
        )
    return {"raw": bursts, "summary": summarize_bursts(bursts)}


async def hitrate(args) -> dict[str, Any]:
    prompts = [
        json.loads(line)["prompt"] for line in CORPUS.read_text().splitlines() if line.strip()
    ]
    rng = random.Random(args.seed)
    order = [rng.choice(prompts[:40]) for _ in range(args.requests)]  # repeats on purpose
    sem = asyncio.Semaphore(args.concurrency)

    async def one(p: str):
        async with sem:
            return await chat(args.base, p, f"hitrate-{args.run}")

    results = await asyncio.gather(*(one(p) for p in order))
    hits = sum(1 for r in results if r["cache"] == "hit")
    ok = [r for r in results if r["status"] == 200]
    return {
        "raw": results,
        "summary": {
            "requests": len(results),
            "ok": len(ok),
            "distinct_prompts": len(set(order)),
            "hits": hits,
            "hit_rate": hits / len(results),
            "hit_rate_ci": list(stats.wilson_ci(hits, len(results))),
            "exact_repeat_ceiling": 1 - len(set(order)) / len(order),
        },
    }


async def steady(args) -> dict[str, Any]:
    stop = time.monotonic() + args.duration
    results: list[dict[str, Any]] = []
    t0 = time.monotonic()

    async def worker():
        while time.monotonic() < stop:
            r = await chat(
                args.base, f"Define idempotency. ({uuid.uuid4().hex[:8]})", f"steady-{args.run}"
            )
            r["t"] -= t0
            results.append(r)

    await asyncio.gather(*(worker() for _ in range(args.concurrency)))
    good = [r for r in results if r["status"] == 200 and r["done"] and not r["error_event"]]
    per_s: dict[int, list[int]] = {}
    for r in results:
        per_s.setdefault(int(r["t"]), [0, 0])
        per_s[int(r["t"])][0] += 1
        per_s[int(r["t"])][1] += int(r in good)
    return {
        "raw": results,
        "summary": {
            "requests": len(results),
            "availability": len(good) / len(results) if results else None,
            "availability_ci": list(stats.wilson_ci(len(good), len(results))) if results else None,
            "failures": len(results) - len(good),
            "failure_statuses": {
                str(s): sum(1 for r in results if r["status"] == s and r not in good)
                for s in {r["status"] for r in results}
            },
            "per_second": {k: {"sent": v[0], "ok": v[1]} for k, v in sorted(per_s.items())},
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["coalesce", "hitrate", "steady"])
    ap.add_argument("--base", default="http://127.0.0.1:31622")
    ap.add_argument("--mock", default="http://127.0.0.1:31623")
    ap.add_argument("--replicas", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--bursts", type=int, default=20)
    ap.add_argument("--n", type=int, default=16)
    ap.add_argument("--requests", type=int, default=400)
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--duration", type=float, default=60)
    ap.add_argument("--seed", type=int, default=stats.DEFAULT_SEED)
    ap.add_argument("--run", default=uuid.uuid4().hex[:8])
    args = ap.parse_args()
    fn = {"coalesce": coalesce, "hitrate": hitrate, "steady": steady}[args.mode]
    res = asyncio.run(fn(args))
    out = args.out / f"replicas{args.replicas}"
    out.mkdir(parents=True, exist_ok=True)
    with (out / f"{args.mode}.jsonl").open("w") as fh:
        for row in res["raw"]:
            fh.write(json.dumps(row) + "\n")
    summary = {"mode": args.mode, "replicas": args.replicas, **res["summary"]}
    (out / f"{args.mode}_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "per_second"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
