"""Multi-instance coordination: cache, rate limit, and single-flight.

Starts N gateway replicas against one Redis and one pair of mock upstreams,
then proves that a cache write on instance A is a hit on instance B, that
the token bucket is global, and that identical concurrent prompts coalesce
across processes.

    python bench/multi_instance.py --instances 2 --out bench/results/multi_instance.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from bench.load import new_session, one_request  # noqa: E402


def env_for(port: int, redis_url: str, tenants_json: str) -> dict[str, str]:
    return {
        **os.environ,
        "GATEWAY_BACKENDS_FILE": str(ROOT / "config" / "bench.json"),
        "GATEWAY_REDIS_URL": redis_url,
        "GATEWAY_EMBEDDING_PROVIDER": "fastembed",
        "GATEWAY_ADMIN_TOKEN": "dev-admin-token",
        "GATEWAY_CACHE_THRESHOLD": "0.84",
        "GATEWAY_CACHE_MARGIN": "0.0",
        "GATEWAY_EMBED_BATCH_MAX": "6",
        "GATEWAY_EMBED_BATCH_WINDOW_MS": "4",
        "GATEWAY_LOG_LEVEL": "WARNING",
        "GATEWAY_API_KEYS": tenants_json,
        "GATEWAY_LOG_FORMAT": "json",
    }


async def wait_ready(client: httpx.AsyncClient, url: str, timeout_s: float = 20.0) -> None:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            r = await client.get(f"{url}/readyz", timeout=2)
            if r.status_code == 200:
                return
        except Exception:
            pass
        await asyncio.sleep(0.3)
    raise RuntimeError(f"{url} never became ready")


async def admin(client: httpx.AsyncClient, url: str, path: str, token: str) -> dict:
    r = await client.get(f"{url}{path}", headers={"x-admin-token": token}, timeout=5)
    r.raise_for_status()
    return r.json()


async def reset(client: httpx.AsyncClient, url: str, token: str, flush: bool) -> None:
    await client.post(
        f"{url}/admin/reset",
        params={"flush_cache": "true" if flush else "false"},
        headers={"x-admin-token": token},
        timeout=5,
    )


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--instances", type=int, default=2)
    parser.add_argument("--redis", default="redis://127.0.0.1:6390/0")
    parser.add_argument(
        "--out", type=Path, default=ROOT / "bench" / "results" / "multi_instance.json"
    )
    parser.add_argument("--base-port", type=int, default=8180)
    parser.add_argument("--no-start", action="store_true", help="instances already running")
    args = parser.parse_args()

    if args.instances < 2:
        print("need at least 2 instances")
        return 2

    # Low-burst tenant so the global limiter is actually the thing under test.
    tenants = json.dumps(
        [
            {
                "api_key": "sk-multi",
                "tenant": "multi",
                "rpm": 6000,
                "tpm": 2_000_000,
                "request_burst": 8,
                "token_burst": 1_000_000,
            },
            {
                "api_key": "sk-dev-acme",
                "tenant": "acme",
                "rpm": 6000,
                "tpm": 2_000_000,
                "request_burst": 500,
                "token_burst": 1_000_000,
            },
        ]
    )
    urls = [f"http://127.0.0.1:{args.base_port + i}" for i in range(args.instances)]
    procs: list = []

    async with httpx.AsyncClient() as admin_client:
        if not args.no_start:
            for i, url in enumerate(urls):
                port = args.base_port + i
                env = env_for(port, args.redis, tenants)
                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "gateway.asgi:app",
                    "--app-dir",
                    "src",
                    "--port",
                    str(port),
                    "--log-level",
                    "warning",
                    env=env,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                procs.append(proc)
                print(f"started {url} pid={proc.pid}")
            for url in urls:
                await wait_ready(admin_client, url)
        else:
            for url in urls:
                await wait_ready(admin_client, url)

        results: dict = {"instances": urls, "redis": args.redis}

        # --- 1. cache write on A, hit on B ---
        await asyncio.gather(*(reset(admin_client, u, "dev-admin-token", True) for u in urls))
        prompt = "How does a token bucket rate limiter work and what does burst size control?"
        r0 = await one_request(
            new_session(1),
            urls[0],
            "sk-dev-acme",
            {"id": "x", "group": "g", "topic": "t", "kind": "canonical", "prompt": prompt},
            model="local",
            max_tokens=8,
        )
        await asyncio.sleep(0.05)
        r1 = await one_request(
            new_session(1),
            urls[1],
            "sk-dev-acme",
            {"id": "x", "group": "g", "topic": "t", "kind": "canonical", "prompt": prompt},
            model="local",
            max_tokens=8,
        )
        results["cross_instance_cache"] = {
            "first_cache": r0.cache,
            "second_cache": r1.cache,
            "ok": r0.cache == "miss" and r1.cache == "hit",
        }
        print(
            f"cross-instance cache: {r0.cache} then {r1.cache} ok={results['cross_instance_cache']['ok']}"
        )

        # --- 2. single-flight across instances ---
        await asyncio.gather(*(reset(admin_client, u, "dev-admin-token", True) for u in urls))
        # Reset mock counters via admin
        try:
            await admin_client.post("http://127.0.0.1:9101/admin/reset", timeout=3)
        except Exception:
            pass
        session = new_session(32)
        prompt2 = "Explain circuit breaker half-open probes and why they matter."
        record = {
            "id": "sf",
            "group": "g",
            "topic": "t",
            "kind": "canonical",
            "prompt": prompt2,
        }

        # 24 identical prompts round-robin across instances
        async def one(i: int):
            url = urls[i % len(urls)]
            return await one_request(
                session, url, "sk-dev-acme", record, model="local", max_tokens=8
            )

        batch = await asyncio.gather(*(one(i) for i in range(24)))
        await session.close()
        hits = sum(1 for r in batch if r.cache == "hit")
        misses = sum(1 for r in batch if r.cache == "miss")
        try:
            local = (await admin_client.get("http://127.0.0.1:9101/admin/stats", timeout=3)).json()
            upstream = int(local.get("started", 0))
        except Exception:
            upstream = -1
        results["cross_instance_singleflight"] = {
            "requests": 24,
            "hits": hits,
            "misses": misses,
            "upstream_started": upstream,
            "ok": upstream <= 3,
        }
        print(f"single-flight: hits={hits} miss={misses} upstream={upstream}")

        # --- 3. global rate limit ---
        # burst=8 for sk-multi. 20 requests split across instances should
        # allow ~8 and 429 the rest, regardless of which instance took them.
        await asyncio.gather(*(reset(admin_client, u, "dev-admin-token", True) for u in urls))
        lim_session = new_session(20)
        limit_record = {
            "id": "rl",
            "group": "g",
            "topic": "t",
            "kind": "canonical",
            "prompt": "rate limit probe unique token bucket",
        }

        async def limited(i: int):
            url = urls[i % len(urls)]
            return await one_request(
                lim_session, url, "sk-multi", limit_record, model="local", max_tokens=4
            )

        lim = await asyncio.gather(*(limited(i) for i in range(20)))
        await lim_session.close()
        allowed = sum(1 for r in lim if r.status == 200)
        rejected = sum(1 for r in lim if r.status == 429)
        results["global_rate_limit"] = {
            "sent": 20,
            "allowed": allowed,
            "rejected_429": rejected,
            "burst": 8,
            # Fail-open on a Redis hiccup would allow everything; we want rejection.
            "ok": 4 <= allowed <= 12 and rejected >= 5,
        }
        print(f"rate limit: allowed={allowed} 429={rejected} (burst=8)")

        # stats snapshot per instance
        results["stats"] = {}
        for url in urls:
            try:
                results["stats"][url] = await admin(
                    admin_client, url, "/admin/stats", "dev-admin-token"
                )
            except Exception as exc:
                results["stats"][url] = {"error": str(exc)}

        ok_all = (
            results["cross_instance_cache"]["ok"]
            and results["cross_instance_singleflight"]["ok"]
            and results["global_rate_limit"]["ok"]
        )
        results["all_ok"] = ok_all
        print("ALL OK" if ok_all else "SOME CHECKS FAILED")

        out = args.out
        out.write_text(json.dumps(results, indent=2, default=str) + "\n")
        print(f"wrote {out}")

    for p in procs:
        p.terminate()
    await asyncio.gather(*(p.wait() for p in procs), return_exceptions=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
