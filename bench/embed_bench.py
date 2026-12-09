"""Measure the embedding service independently of the gateway.

This is how you answer "is a semantic hit slow because of the model, or
because of the gateway?" The service exposes queue, infer, and batch
histograms; this script produces the latency/throughput table.

    python bench/embed_bench.py --url http://127.0.0.1:8100
    python bench/embed_bench.py --in-process   # same load, no HTTP hop
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from gateway.cache.embedding import FastEmbedProvider  # noqa: E402


def pct(values: list[float], p: float) -> float:
    v = sorted(values)
    return v[max(0, min(len(v) - 1, int(p / 100 * len(v) + 0.999999) - 1))]


async def one_http(client: httpx.AsyncClient, url: str, texts: list[str]) -> tuple[float, int]:
    t = time.perf_counter()
    r = await client.post(f"{url}/embed", json={"texts": texts})
    r.raise_for_status()
    dt = time.perf_counter() - t
    meta = r.json().get("meta") or {}
    return dt * 1000, int(meta.get("queued_ms") or 0)


async def run_http(url: str, concurrency: int, batch: int, reps: int) -> dict:
    timeout = httpx.Timeout(10.0, connect=2.0)
    limits = httpx.Limits(max_connections=concurrency + 4, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(timeout=timeout, limits=limits) as client:
        await one_http(client, url, ["warmup"] * batch)
        lat: list[float] = []
        queued: list[float] = []
        started = time.perf_counter()
        for _ in range(reps):
            rs = await asyncio.gather(
                *(
                    one_http(client, url, [f"prompt {i} rep {_}"] * batch)
                    for i in range(concurrency)
                )
            )
            lat.extend(r[0] for r in rs)
            queued.extend(r[1] for r in rs)
        wall = time.perf_counter() - started
    n = len(lat)
    texts = n * batch
    return {
        "mode": "http",
        "concurrency": concurrency,
        "batch": batch,
        "n_calls": n,
        "texts": texts,
        "wall_s": round(wall, 3),
        "throughput_texts_per_s": round(texts / wall, 1),
        "latency_ms": {
            "p50": round(pct(lat, 50), 1),
            "p95": round(pct(lat, 95), 1),
            "p99": round(pct(lat, 99), 1),
            "mean": round(statistics.mean(lat), 1),
        },
        "queued_ms_p50": round(pct(queued, 50), 1) if queued else None,
        "queued_ms_p95": round(pct(queued, 95), 1) if queued else None,
    }


def run_local(concurrency: int, batch: int, reps: int, provider: FastEmbedProvider) -> dict:
    async def main() -> dict:
        await provider.embed_batch(["warmup"] * batch)
        started = time.perf_counter()
        n = 0
        for _ in range(reps):
            await asyncio.gather(
                *(provider.embed_batch([f"local {i} {_}"] * batch) for i in range(concurrency))
            )
            n += concurrency
        wall = time.perf_counter() - started
        return {
            "mode": "in-process",
            "concurrency": concurrency,
            "batch": batch,
            "n_calls": n,
            "texts": n * batch,
            "wall_s": round(wall, 3),
            "throughput_texts_per_s": round(n * batch / wall, 1),
            "latency_ms": {
                "p50": None,
                "p95": None,
                "p99": None,
                "mean": round(wall / reps * 1000, 1),
            },
            "queued_ms_p50": None,
            "queued_ms_p95": None,
        }

    return asyncio.run(main())


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8100")
    parser.add_argument("--in-process", action="store_true")
    parser.add_argument("--reps", type=int, default=8)
    parser.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "embed_bench.json")
    args = parser.parse_args()

    rows = []
    grid = [(1, 1), (4, 1), (8, 1), (16, 1), (8, 6), (16, 6), (32, 1)]
    if args.in_process:
        provider = FastEmbedProvider("BAAI/bge-small-en-v1.5")
        for conc, batch in grid:
            row = run_local(conc, batch, args.reps, provider)
            rows.append(row)
            print(f"in-process c={conc:2d} b={batch} {row['throughput_texts_per_s']:7.1f} txt/s")
    else:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{args.url}/readyz")
            r.raise_for_status()
            print("service:", r.json())
        for conc, batch in grid:
            row = await run_http(args.url, conc, batch, args.reps)
            rows.append(row)
            print(
                f"http        c={conc:2d} b={batch} "
                f"p50={row['latency_ms']['p50']:6.1f}ms "
                f"p95={row['latency_ms']['p95']:6.1f}ms "
                f"{row['throughput_texts_per_s']:7.1f} txt/s "
                f"q_p95={row['queued_ms_p95']}ms"
            )

    args.out.write_text(json.dumps({"rows": rows}, indent=2) + "\n")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
