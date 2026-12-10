"""Phase 7: fault injection under steady load, checked against the failure contract.

Topology (scripts/paper_faults.sh starts it): toxiproxy sits between the gateway
and Redis, the embedding service and both upstream mocks, so faults are real
network faults rather than mocked exceptions. Upstream application faults
(5xx bursts, mid-stream stalls and truncation) use the mock's /admin/config.

Each scenario: inject the fault for --fault-s seconds, clear it, observe
recovery for --recover-s seconds, while --workers clients stream continuously.
Half the requests use a unique prompt (a miss, so the upstream path is
exercised); half repeat a small pool (hits, and the truncation check).

The contract from the README, checked at the client:
  C1 no 200 followed by silence: every 200 stream ends with `data: [DONE]`
  C2 a mid-stream failure is `event: error` followed by `data: [DONE]`
  C3 a truncated answer is never cached (re-asked afterwards, it is not
     served back from the cache)
  C4 503 only when no backend is left

    python -m bench.paper.faults setup        # create the proxies
    python -m bench.paper.faults run --out bench/results/paper/faults
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from bench.paper import meta as run_meta
from bench.paper import stats

TOXI = "http://127.0.0.1:8474"
GATEWAY = "http://127.0.0.1:8088"
MOCK_LOCAL = "http://127.0.0.1:9101"
MOCK_HOSTED = "http://127.0.0.1:9102"
KEY = "sk-dev-acme"

PROXIES = {
    "redis": ("127.0.0.1:26390", "127.0.0.1:6390"),
    "embed": ("127.0.0.1:28100", "127.0.0.1:8100"),
    "up_local": ("127.0.0.1:29101", "127.0.0.1:9101"),
    "up_hosted": ("127.0.0.1:29102", "127.0.0.1:9102"),
}
POOL = [
    f"In one paragraph, explain {topic}."
    for topic in (
        "token bucket rate limiting",
        "circuit breakers",
        "consistent hashing",
        "write-ahead logging",
        "the CAP theorem",
        "backpressure in streaming systems",
        "idempotency keys",
        "exponential backoff with jitter",
        "Bloom filters",
        "two-phase commit",
        "vector clocks",
        "connection pooling",
        "head-of-line blocking",
        "TLS session resumption",
        "copy-on-write",
        "leader election",
        "rate limiting at the edge",
        "cache stampedes",
        "server-sent events",
        "tail latency",
    )
]


@dataclass
class Req:
    scenario: str
    window: str  # fault | recover
    t_start: float
    t_end: float = 0.0
    prompt: str = ""
    pooled: bool = False
    status: int = 0
    cache: str = ""
    frames: int = 0
    content: str = ""
    saw_error_event: bool = False
    saw_done: bool = False
    done_after_error: bool = False
    exception: str | None = None


@dataclass
class Scenario:
    name: str
    apply: Callable[[httpx.AsyncClient], Awaitable[None]]
    clear: Callable[[httpx.AsyncClient], Awaitable[None]]
    no_backend_left: bool = False
    notes: str = ""


@dataclass
class Report:
    scenarios: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------
# Contract (pure; unit tested)
# --------------------------------------------------------------------------


def parse_sse(raw: str) -> dict[str, Any]:
    frames, content = 0, []
    saw_error = saw_done = done_after_error = False
    event = None
    for line in raw.split("\n"):
        if line.startswith("event:"):
            event = line[6:].strip()
            if event == "error":
                saw_error = True
            continue
        if not line.startswith("data:"):
            if line == "":
                event = None
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            saw_done = True
            done_after_error = saw_error
            continue
        frames += 1
        if event == "error":
            continue
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            continue
        for choice in obj.get("choices") or []:
            piece = (choice.get("delta") or {}).get("content")
            if piece:
                content.append(piece)
    return {
        "frames": frames,
        "content": "".join(content),
        "saw_error_event": saw_error,
        "saw_done": saw_done,
        "done_after_error": done_after_error,
    }


def violations(r: Req, no_backend_left: bool) -> list[str]:
    out: list[str] = []
    if r.status == 200:
        if not r.saw_done:
            out.append("C1_200_without_done")
        elif not r.content and not r.saw_error_event:
            out.append("C1_200_silent")
        if r.saw_error_event and not r.done_after_error:
            out.append("C2_error_without_done")
    if r.status == 503 and not no_backend_left:
        out.append("C4_503_with_backend_available")
    return out


def ok(r: Req) -> bool:
    return r.status == 200 and r.saw_done and not r.saw_error_event and bool(r.content)


def recovery_time(reqs: list[Req], cleared_at: float, k: int = 5) -> float | None:
    """Seconds from clearing the fault until the first of k consecutive successes.

    Only requests that need an upstream count: pooled prompts can be served
    from the cache while every backend is still down, which would make
    recovery look instant.
    """
    after = sorted(
        (r for r in reqs if r.t_start >= cleared_at and not r.pooled), key=lambda r: r.t_end
    )
    run = 0
    for i, r in enumerate(after):
        run = run + 1 if ok(r) else 0
        if run == k:
            return max(0.0, after[i - k + 1].t_end - cleared_at)
    return None


def summarize(
    name: str,
    reqs: list[Req],
    sc_no_backend: bool,
    cleared_at: float,
    truncation_checks: list[dict],
) -> dict[str, Any]:
    out: dict[str, Any] = {"requests": len(reqs)}
    for window in ("fault", "recover"):
        rs = [r for r in reqs if r.window == window]
        good = sum(ok(r) for r in rs)
        out[window] = {
            "requests": len(rs),
            "availability": good / len(rs) if rs else None,
            "availability_ci": list(stats.wilson_ci(good, len(rs))) if rs else None,
            "status": {
                str(s): sum(1 for r in rs if r.status == s) for s in sorted({r.status for r in rs})
            },
            "error_events": sum(r.saw_error_event for r in rs),
            "hits": sum(r.cache == "hit" for r in rs),
        }
    v: dict[str, int] = {}
    for r in reqs:
        for item in violations(r, sc_no_backend and r.window == "fault"):
            v[item] = v.get(item, 0) + 1
    cached_truncations = sum(1 for c in truncation_checks if c["served_truncated_from_cache"])
    if cached_truncations:
        v["C3_truncated_answer_cached"] = cached_truncations
    out["violations"] = v
    out["truncation_rechecks"] = len(truncation_checks)
    out["recovery_s"] = recovery_time(reqs, cleared_at)
    return out


# --------------------------------------------------------------------------
# Fault controls
# --------------------------------------------------------------------------


async def toxi(client: httpx.AsyncClient, method: str, path: str, body: dict | None = None):
    r = await client.request(method, f"{TOXI}{path}", json=body)
    if r.status_code >= 400 and not (method == "DELETE" and r.status_code == 404):
        raise RuntimeError(f"toxiproxy {method} {path}: {r.status_code} {r.text}")
    return r


async def setup_proxies() -> None:
    async with httpx.AsyncClient(timeout=5) as c:
        for name, (listen, upstream) in PROXIES.items():
            await toxi(c, "DELETE", f"/proxies/{name}")
            await toxi(
                c,
                "POST",
                "/proxies",
                {"name": name, "listen": listen, "upstream": upstream, "enabled": True},
            )


def add_toxic(proxy: str, kind: str, attrs: dict, stream: str = "downstream"):
    async def apply(c: httpx.AsyncClient) -> None:
        await toxi(
            c,
            "POST",
            f"/proxies/{proxy}/toxics",
            {"name": f"{kind}_{stream}", "type": kind, "stream": stream, "attributes": attrs},
        )

    return apply


def both_streams(proxy: str, kind: str, attrs: dict):
    a, b = add_toxic(proxy, kind, attrs, "downstream"), add_toxic(proxy, kind, attrs, "upstream")

    async def apply(c: httpx.AsyncClient) -> None:
        await a(c)
        await b(c)

    return apply


def clear_toxics(*proxies: str):
    async def clear(c: httpx.AsyncClient) -> None:
        for p in proxies:
            for t in (await toxi(c, "GET", f"/proxies/{p}/toxics")).json():
                await toxi(c, "DELETE", f"/proxies/{p}/toxics/{t['name']}")
            await toxi(c, "POST", f"/proxies/{p}", {"enabled": True})

    return clear


def set_proxy(proxy: str, enabled: bool):
    async def apply(c: httpx.AsyncClient) -> None:
        await toxi(c, "POST", f"/proxies/{proxy}", {"enabled": enabled})

    return apply


def mock(url: str, **cfg):
    async def apply(c: httpx.AsyncClient) -> None:
        r = await c.post(f"{url}/admin/config", json=cfg)
        r.raise_for_status()

    return apply


MOCK_DEFAULTS = {
    "http_error_rate": 0.0,
    "stall_after_tokens": None,
    "truncate_after_tokens": None,
    "down": False,
}


def mocks_reset():
    a, b = mock(MOCK_LOCAL, **MOCK_DEFAULTS), mock(MOCK_HOSTED, **MOCK_DEFAULTS)

    async def clear(c: httpx.AsyncClient) -> None:
        await a(c)
        await b(c)

    return clear


def combine(*fns):
    async def run(c: httpx.AsyncClient) -> None:
        for f in fns:
            await f(c)

    return run


def scenarios() -> list[Scenario]:
    clear_all = combine(clear_toxics(*PROXIES), mocks_reset())
    return [
        Scenario("baseline", combine(), clear_all),
        Scenario("redis_down", set_proxy("redis", False), clear_all),
        Scenario(
            "redis_latency_200ms", both_streams("redis", "latency", {"latency": 200}), clear_all
        ),
        Scenario(
            "redis_latency_1s", both_streams("redis", "latency", {"latency": 1000}), clear_all
        ),
        Scenario(
            "redis_latency_5s", both_streams("redis", "latency", {"latency": 5000}), clear_all
        ),
        Scenario("redis_reset", add_toxic("redis", "reset_peer", {"timeout": 0}), clear_all),
        Scenario(
            "embedder_slow_1s", both_streams("embed", "latency", {"latency": 1000}), clear_all
        ),
        Scenario(
            "upstream_5xx_burst",
            mock(MOCK_LOCAL, http_error_rate=1.0),
            clear_all,
            notes="local 5xx; hosted healthy",
        ),
        Scenario(
            "upstream_stall_midstream",
            mock(MOCK_LOCAL, stall_after_tokens=6, stall_seconds=60),
            clear_all,
        ),
        Scenario(
            "upstream_truncate_midstream", mock(MOCK_LOCAL, truncate_after_tokens=6), clear_all
        ),
        Scenario(
            "upstream_conn_reset", add_toxic("up_local", "reset_peer", {"timeout": 300}), clear_all
        ),
        Scenario(
            "upstream_net_truncate", add_toxic("up_local", "limit_data", {"bytes": 1500}), clear_all
        ),
        Scenario(
            "all_backends_down",
            combine(mock(MOCK_LOCAL, down=True), mock(MOCK_HOSTED, down=True)),
            clear_all,
            no_backend_left=True,
        ),
    ]


# --------------------------------------------------------------------------
# Load
# --------------------------------------------------------------------------


async def one_request(client: httpx.AsyncClient, req: Req) -> None:
    body = {
        "model": "local",
        "stream": True,
        "temperature": 0,
        "max_tokens": 48,
        "messages": [{"role": "user", "content": req.prompt}],
    }
    raw = []
    try:
        async with client.stream(
            "POST",
            f"{GATEWAY}/v1/chat/completions",
            json=body,
            headers={"authorization": f"Bearer {KEY}"},
        ) as resp:
            req.status = resp.status_code
            req.cache = resp.headers.get("x-gateway-cache", "")
            async for chunk in resp.aiter_text():
                raw.append(chunk)
    except Exception as exc:
        req.exception = f"{type(exc).__name__}: {exc}"
    parsed = parse_sse("".join(raw)) if req.status == 200 else {}
    for k, v in parsed.items():
        setattr(req, k, v)
    req.t_end = time.monotonic()


async def load(
    client,
    scenario: str,
    window: dict,
    stop: asyncio.Event,
    sink: list[Req],
    rng: random.Random,
    workers: int,
):
    async def worker() -> None:
        while not stop.is_set():
            pooled = rng.random() < 0.5
            prompt = (
                rng.choice(POOL) if pooled else f"{rng.choice(POOL)} (case {uuid.uuid4().hex[:10]})"
            )
            r = Req(
                scenario=scenario,
                window=window["name"],
                t_start=time.monotonic(),
                prompt=prompt,
                pooled=pooled,
            )
            await one_request(client, r)
            sink.append(r)

    await asyncio.gather(*(worker() for _ in range(workers)))


async def recheck_truncations(client, reqs: list[Req]) -> list[dict]:
    """C3: a prompt whose answer was cut off must not be served that cut-off text."""
    seen: dict[str, str] = {}
    for r in reqs:
        if r.saw_error_event and r.content:
            seen.setdefault(r.prompt, r.content)
    out = []
    for prompt, truncated in list(seen.items())[:50]:
        again = Req(scenario="recheck", window="recheck", t_start=time.monotonic(), prompt=prompt)
        await one_request(client, again)
        out.append(
            {
                "prompt": prompt,
                "truncated_len": len(truncated),
                "recheck_cache": again.cache,
                "served_truncated_from_cache": again.cache == "hit" and again.content == truncated,
            }
        )
    return out


async def run(args) -> int:
    rng = random.Random(args.seed)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    limits = httpx.Limits(max_connections=args.workers * 2, max_keepalive_connections=args.workers)
    report: dict[str, Any] = {}
    raw = (out / "requests.jsonl").open("w")
    selected = [s for s in scenarios() if not args.only or s.name in args.only]
    async with (
        httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5), limits=limits) as client,
        httpx.AsyncClient(timeout=10) as ctl,
    ):
        for sc in selected:
            print(f"==> {sc.name}", flush=True)
            await sc.clear(ctl)
            reqs: list[Req] = []
            window = {"name": "fault"}
            stop = asyncio.Event()
            task = asyncio.create_task(load(client, sc.name, window, stop, reqs, rng, args.workers))
            await sc.apply(ctl)
            await asyncio.sleep(args.fault_s)
            await sc.clear(ctl)
            cleared_at = time.monotonic()
            window["name"] = "recover"
            await asyncio.sleep(args.recover_s)
            stop.set()
            await task
            checks = await recheck_truncations(client, reqs)
            report[sc.name] = summarize(sc.name, reqs, sc.no_backend_left, cleared_at, checks)
            report[sc.name]["notes"] = sc.notes
            report[sc.name]["truncation_checks"] = checks
            for r in reqs:
                raw.write(json.dumps(asdict(r)) + "\n")
            print(
                json.dumps({k: v for k, v in report[sc.name].items() if k != "truncation_checks"}),
                flush=True,
            )
    raw.close()
    total = {}
    for s in report.values():
        for k, n in s["violations"].items():
            total[k] = total.get(k, 0) + n
    summary = {"violations_total": total, "scenarios": report}
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    run_meta.write(
        out,
        run_meta.collect(
            phase="faults",
            seed=args.seed,
            redis_url="redis://127.0.0.1:6390/0",
            config={
                "workers": args.workers,
                "fault_s": args.fault_s,
                "recover_s": args.recover_s,
                "proxies": PROXIES,
                "scenarios": [s.name for s in selected],
            },
        ),
    )
    print("violations:", total or "none")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup")
    r = sub.add_parser("run")
    r.add_argument("--out", type=Path, default=Path("bench/results/paper/faults"))
    r.add_argument("--workers", type=int, default=8)
    r.add_argument("--fault-s", type=float, default=30)
    r.add_argument("--recover-s", type=float, default=30)
    r.add_argument("--seed", type=int, default=stats.DEFAULT_SEED)
    r.add_argument("--only", nargs="*")
    args = ap.parse_args()
    if args.cmd == "setup":
        asyncio.run(setup_proxies())
        return 0
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
