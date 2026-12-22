"""Open-loop load generator for the overload experiment.

Open loop: every request has a send time fixed in advance (a burst sends all
of them at t=0, a steady phase sends at a constant rate). A slow server never
slows the sender down, which is what makes overload visible. A closed-loop
client (N workers each waiting for its reply) would hide it.

Each request has a hard client deadline (default 30 s, counted from its
scheduled send time). At the deadline the client gives up and closes the
connection, like a user or an upstream timeout would.

Per request (requests.jsonl):
  rid, phase, t_sched, t_sent, t_conn (TCP connected), status, retry_after,
  code (error code from the JSON body), t_headers, t_first (first content
  token), t_end, tokens, outcome:
    ok       - stream finished ([DONE]) before the deadline
    refused  - non-200 answer before the deadline (503, 429, ...)
    deadline - still waiting or streaming at the deadline; the client left
    error    - connection error
All times are time.time().

Every second (samples.jsonl): gateway /metrics (in-flight, queue gauges,
refusals) and backend /stats, plus the sender's own health: event-loop lag
(how late a 100 ms timer fires) and how many sends were late.

    python experiments/overload_queue/loadgen.py --url http://127.0.0.1:8090 \
      --schedule burst:1000 --out runs/x
    python experiments/overload_queue/loadgen.py --schedule steady:5x120,10x120 ...
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import time
from pathlib import Path

import aiohttp

try:
    import uvloop
except ImportError:  # pragma: no cover
    uvloop = None

TOPICS = [
    "connection pooling",
    "rate limiting",
    "circuit breakers",
    "consistent hashing",
    "write-ahead logs",
    "bloom filters",
    "leader election",
    "backpressure",
]


def parse_schedule(spec: str) -> list[tuple[float, str]]:
    """Return [(offset_s, phase)] send times."""
    kind, _, rest = spec.partition(":")
    out: list[tuple[float, str]] = []
    if kind == "burst":
        n = int(rest)
        out = [(0.0, "burst")] * n
    elif kind == "steady":
        t = 0.0
        for i, part in enumerate(rest.split(",")):
            rate, _, dur = part.partition("x")
            rate_f, dur_f = float(rate), float(dur)
            n = round(rate_f * dur_f)
            phase = f"p{i}_{rate}rps"
            out += [(t + k / rate_f, phase) for k in range(n)]
            t += dur_f
    else:
        raise SystemExit(f"bad schedule {spec!r}")
    return out


METRIC = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+([0-9eE+.\-]+|NaN|\+Inf)$")


def parse_metrics(text: str, prefixes: tuple[str, ...]) -> dict[str, float]:
    out: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line[0] == "#" or not line.startswith(prefixes):
            continue
        m = METRIC.match(line)
        if m:
            out[m.group(1) + (m.group(2) or "")] = float(m.group(3))
    return out


async def one(
    session: aiohttp.ClientSession,
    args: argparse.Namespace,
    i: int,
    t0: float,
    offset: float,
    phase: str,
    run: str,
    rng: random.Random,
    fh,
    counters: dict,
) -> None:
    t_sched = t0 + offset
    delay = t_sched - time.time()
    if delay > 0:
        await asyncio.sleep(delay)
    rid = f"{run}-{i}"
    rec: dict = {"rid": rid, "phase": phase, "t_sched": t_sched, "t_sent": time.time()}
    if rec["t_sent"] - t_sched > 0.1:
        counters["late"] += 1
    topic = rng.choice(TOPICS)
    # Unique prompt: the rid alone makes every prompt distinct (no cache reuse).
    prompt = f"rid={rid} Explain {topic} in a few sentences. Nonce {rng.getrandbits(64):x}."
    body = {
        "model": args.model,
        "stream": True,
        "max_tokens": args.max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {"authorization": f"Bearer {args.key}", "x-gateway-cache-bypass": "1"}
    tokens = 0
    outcome = "error"
    trace_ctx = {"rec": rec}
    try:
        async with asyncio.timeout_at(
            asyncio.get_running_loop().time() + (t_sched + args.deadline - time.time())
        ):
            async with session.post(
                args.url + "/v1/chat/completions",
                json=body,
                headers=headers,
                trace_request_ctx=trace_ctx,
            ) as resp:
                rec["status"] = resp.status
                rec["t_headers"] = time.time()
                rec["retry_after"] = resp.headers.get("retry-after")
                rec["refusal"] = resp.headers.get("x-gateway-refusal")
                if resp.status != 200:
                    try:
                        err = await resp.json(content_type=None)
                        rec["code"] = (err.get("error") or {}).get("code")
                    except Exception:
                        rec["code"] = None
                    outcome = "refused"
                else:
                    done = False
                    async for raw in resp.content:
                        line = raw.strip()
                        if not line.startswith(b"data:"):
                            continue
                        data = line[5:].strip()
                        if data == b"[DONE]":
                            done = True
                            break
                        try:
                            ev = json.loads(data)
                        except ValueError:
                            continue
                        if ev.get("error"):
                            rec["code"] = (ev["error"] or {}).get("code") or "in_band_error"
                            break
                        for ch in ev.get("choices") or []:
                            if (ch.get("delta") or {}).get("content"):
                                if tokens == 0:
                                    rec["t_first"] = time.time()
                                tokens += 1
                    outcome = "ok" if done else "error"
    except TimeoutError:
        outcome = "deadline"
    except (aiohttp.ClientError, OSError) as exc:
        rec["exc"] = type(exc).__name__
        outcome = "error"
    rec["t_end"] = time.time()
    rec["tokens"] = tokens
    rec["outcome"] = outcome
    counters[outcome] = counters.get(outcome, 0) + 1
    fh.write(json.dumps(rec) + "\n")


async def sampler(args, session, stop: asyncio.Event, fh, counters: dict) -> None:
    loop = asyncio.get_running_loop()
    lag_max = 0.0

    async def lag_probe() -> None:
        nonlocal lag_max
        while not stop.is_set():
            t = loop.time()
            await asyncio.sleep(0.1)
            lag_max = max(lag_max, loop.time() - t - 0.1)

    probe = asyncio.create_task(lag_probe())
    prefixes = (
        "gateway_inflight_requests",
        "gateway_backend_inflight",
        "gateway_backend_queue",
        "gateway_admission_",
        "gateway_requests_total",
    )
    while not stop.is_set():
        t = time.time()
        rec: dict = {"t": t, "loop_lag_max_s": round(lag_max, 4), "late_sends": counters["late"]}
        lag_max = 0.0
        try:
            async with session.get(
                args.url + "/metrics", timeout=aiohttp.ClientTimeout(total=2)
            ) as r:
                rec["gw"] = parse_metrics(await r.text(), prefixes)
        except Exception as exc:  # the sample is skipped, not invented
            rec["gw_error"] = type(exc).__name__
        if args.backend:
            try:
                async with session.get(
                    args.backend + "/stats", timeout=aiohttp.ClientTimeout(total=2)
                ) as r:
                    rec["be"] = await r.json()
            except Exception as exc:
                rec["be_error"] = type(exc).__name__
        rec["client"] = dict(counters)
        fh.write(json.dumps(rec) + "\n")
        await asyncio.sleep(max(0.0, 1.0 - (time.time() - t)))
    probe.cancel()


async def run(args: argparse.Namespace, out: Path) -> None:
    sched = parse_schedule(args.schedule)
    rng = random.Random(args.seed)
    counters: dict = {"late": 0}

    async def on_conn_end(session, ctx, params):
        if ctx.trace_request_ctx:
            ctx.trace_request_ctx["rec"]["t_conn"] = time.time()

    trace = aiohttp.TraceConfig()
    trace.on_connection_create_end.append(on_conn_end)
    # limit=0: no client-side connection cap. aiohttp's default (100) would be
    # a queue inside the load generator and hide the gateway's behaviour.
    conn = aiohttp.TCPConnector(limit=0, force_close=True)
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=None, sock_read=None)
    async with (
        aiohttp.ClientSession(connector=conn, timeout=timeout, trace_configs=[trace]) as session,
        aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=4)) as mon,
    ):
        stop = asyncio.Event()
        with (out / "requests.jsonl").open("w") as fh, (out / "samples.jsonl").open("w") as sh:
            samp = asyncio.create_task(sampler(args, mon, stop, sh, counters))
            await asyncio.sleep(1.5)  # a baseline sample before any load
            t0 = time.time() + 0.5
            tasks = [
                asyncio.create_task(one(session, args, i, t0, off, ph, args.run, rng, fh, counters))
                for i, (off, ph) in enumerate(sched)
            ]
            await asyncio.gather(*tasks)
            await asyncio.sleep(args.tail)  # let the gateway and backend settle
            stop.set()
            await samp
    meta = {
        "schedule": args.schedule,
        "requests": len(sched),
        "deadline_s": args.deadline,
        "t0": t0,
        "seed": args.seed,
        "url": args.url,
        "max_tokens": args.max_tokens,
        "outcomes": {k: v for k, v in counters.items()},
    }
    (out / "loadgen_meta.json").write_text(json.dumps(meta, indent=1))
    print(json.dumps(meta["outcomes"]))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8090")
    p.add_argument("--backend", default="http://127.0.0.1:9200")
    p.add_argument("--key", default="sk-exp-overload")
    p.add_argument("--model", default="fake")
    p.add_argument("--max-tokens", type=int, default=100)
    p.add_argument("--schedule", required=True)
    p.add_argument("--deadline", type=float, default=30.0)
    p.add_argument("--tail", type=float, default=5.0)
    p.add_argument("--seed", type=int, default=20261222)
    p.add_argument("--run", default="r")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    if uvloop is not None:
        uvloop.install()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    asyncio.run(run(a, out))


if __name__ == "__main__":
    main()
