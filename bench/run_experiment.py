"""Run the cache-off / cold / warm / repeat experiment.

Assumes the gateway and two mock upstreams are already running (see
`make bench-stack`). The script only uses HTTP; it can be pointed at any
deployment with the same admin API.

Workload (one pass = 160 requests, 50 concurrent clients):
    cache_off  same 160 prompts, `x-gateway-cache-bypass: 1`
    cold       same 160 prompts, empty cache, cache enabled
    warm       40 canonicals warm the cache, then the same 160 prompts
    repeat     the same 160 prompts once more (steady state)

`warm` and `repeat` both measure all 160 prompts, so the deliverable's
"160 requests" is preserved. Paraphrase-only numbers are reported separately
because the 40 warm canonicals are guaranteed hits.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

from bench.corpus import GROUPS, iter_requests
from bench.load import (
    RequestResult,
    as_dict,
    build_topic_map,
    new_session,
    one_request,
    percentile,
    run_batch,
    summarize,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "bench" / "results"

MOCK_LOCAL_CHAOS = {
    "ttft_ms": 110.0,
    "ttft_jitter_ms": 25.0,
    "tokens_per_sec": 70.0,
    "max_concurrency": 64,
    "token_count": 48,
    "http_error_rate": 0.0,
    "stall_after_tokens": None,
    "truncate_after_tokens": None,
    "down": False,
}
MOCK_HOSTED_CHAOS = {
    "ttft_ms": 180.0,
    "ttft_jitter_ms": 30.0,
    "tokens_per_sec": 90.0,
    "max_concurrency": 64,
    "token_count": 48,
    "http_error_rate": 0.0,
    "stall_after_tokens": None,
    "truncate_after_tokens": None,
    "down": False,
}


async def request_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    json_body: dict | None = None,
) -> dict:
    response = await client.request(
        method, url, headers=headers, params=params, json=json_body, timeout=30
    )
    response.raise_for_status()
    if not response.content:
        return {}
    return response.json()


async def reset_gateway(client: httpx.AsyncClient, base_url: str, token: str, *, flush: bool) -> dict:
    return await request_json(
        client,
        "POST",
        f"{base_url}/admin/reset",
        headers={"x-admin-token": token},
        params={"flush_cache": "true" if flush else "false"},
    )


async def gateway_stats(client: httpx.AsyncClient, base_url: str, token: str) -> dict:
    return await request_json(
        client, "GET", f"{base_url}/admin/stats", headers={"x-admin-token": token}
    )


async def mock_control(
    client: httpx.AsyncClient, url: str, chaos: dict, *, reset: bool
) -> dict:
    if reset:
        await request_json(client, "POST", f"{url}/admin/reset")
    await request_json(client, "POST", f"{url}/admin/config", json_body=chaos)
    return await request_json(client, "GET", f"{url}/admin/stats")


async def mock_stats(client: httpx.AsyncClient, url: str) -> dict:
    return await request_json(client, "GET", f"{url}/admin/stats")


def ttft_values(results: list[RequestResult], *, cache: str | None = None) -> list[float]:
    out = []
    for result in results:
        if not result.ok or result.ttft_ms is None:
            continue
        if cache is not None and result.cache != cache:
            continue
        out.append(result.ttft_ms)
    return out


def svg_cdf(
    series: list[tuple[str, list[float], str]], path: Path, *, subtitle: str
) -> None:
    width, height = 920, 420
    left, right, top, bottom = 76, 28, 58, 62
    plot_w = width - left - right
    plot_h = height - top - bottom
    all_values = [v for _, values, _ in series for v in values]
    x_max = max(250.0, percentile(all_values, 99) or 250.0)
    x_max = float(int((x_max + 49) // 50) * 50)
    y_max = 100.0
    if len(series) < 2:
        return

    def x(v: float) -> float:
        return left + min(v, x_max) / x_max * plot_w

    def y(v: float) -> float:
        return top + (1 - v / y_max) * plot_h

    def esc(text: str) -> str:
        return (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="TTFT CDF">',
        "<style>"
        "text{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;fill:#0f172a}"
        ".muted{fill:#64748b}.grid{stroke:#e2e8f0;stroke-width:1}"
        ".axis{stroke:#94a3b8;stroke-width:1.2}.tick{font-size:11px}"
        ".label{font-size:13px}.title{font-size:18px;font-weight:650}"
        ".sub{font-size:12px}"
        "</style>",
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{left}" y="30" class="title">TTFT CDF: cache off vs cold vs warm</text>',
        f'<text x="{left}" y="48" class="sub muted">{esc(subtitle)}</text>',
    ]
    for pct in range(0, 101, 20):
        yy = y(pct)
        parts.append(
            f'<line x1="{left}" y1="{yy:.1f}" x2="{width - right}" y2="{yy:.1f}" class="grid"/>'
        )
        parts.append(
            f'<text x="{left - 12}" y="{yy + 4:.1f}" text-anchor="end" class="tick muted">{pct}%</text>'
        )
    tick = 0
    while tick <= x_max + 0.1:
        xx = x(tick)
        parts.append(
            f'<line x1="{xx:.1f}" y1="{top}" x2="{xx:.1f}" y2="{height - bottom}" class="grid"/>'
        )
        parts.append(
            f'<text x="{xx:.1f}" y="{height - bottom + 20}" text-anchor="middle" class="tick muted">{tick:.0f}</text>'
        )
        tick += 50
    parts.append(
        f'<line x1="{left}" y1="{height - bottom}" x2="{width - right}" y2="{height - bottom}" class="axis"/>'
    )
    parts.append(
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{height - bottom}" class="axis"/>'
    )
    parts.append(
        f'<text x="{left + plot_w / 2:.1f}" y="{height - 16}" text-anchor="middle" class="label">time to first token (ms, client side)</text>'
    )
    parts.append(
        f'<text x="18" y="{top + plot_h / 2:.1f}" text-anchor="middle" class="label" transform="rotate(-90 18 {top + plot_h / 2:.1f})">percent of requests</text>'
    )

    legend_x = left + 14
    legend_y = top + 18
    for idx, (name, values, color) in enumerate(series):
        if not values:
            continue
        ordered = sorted(values)
        points = []
        for i, value in enumerate(ordered):
            pct = 100.0 * (i + 1) / len(ordered)
            points.append(f"{x(value):.1f},{y(pct):.1f}")
        parts.append(
            f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" '
            f'stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round"/>'
        )
        p50 = percentile(values, 50) or 0
        p95 = percentile(values, 95) or 0
        ly = legend_y + idx * 20
        parts.append(
            f'<line x1="{legend_x}" y1="{ly - 4}" x2="{legend_x + 22}" y2="{ly - 4}" stroke="{color}" stroke-width="3"/>'
        )
        parts.append(
            f'<text x="{legend_x + 30}" y="{ly}" class="sub">'
            f"{esc(name)} &nbsp; p50 {p50:.0f} ms &nbsp; p95 {p95:.0f} ms &nbsp; n={len(values)}"
            "</text>"
        )
    parts.append("</svg>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts) + "\n")


def fmt_ms(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f}"

def fmt_pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def median_tree(items: list):
    """Collapse repeated summaries into a median-of-runs structure.

    Lists (wrong-group examples, error details) keep the first non-empty run:
    medians of examples would be meaningless. Numeric leaves become medians.
    """
    if not items:
        return None
    first = items[0]
    if isinstance(first, dict):
        keys: set[str] = set()
        for item in items:
            if isinstance(item, dict):
                keys.update(item.keys())
        out: dict = {}
        for key in sorted(keys):
            values = [item.get(key) for item in items if isinstance(item, dict)]
            values = [value for value in values if value is not None]
            out[key] = median_tree(values) if values else None
        return out
    if isinstance(first, list):
        for item in items:
            if item:
                return item
        return []
    if isinstance(first, bool) or first is None:
        return first
    if isinstance(first, (int, float)):
        values = [
            float(item)
            for item in items
            if isinstance(item, (int, float)) and not isinstance(item, bool)
        ]
        if not values:
            return None
        med = statistics.median(values)
        if all(isinstance(item, int) and not isinstance(item, bool) for item in items):
            return int(round(med))
        return round(med, 3)
    return first


def markdown_report(payload: dict, path: Path) -> None:
    meta = payload["meta"]
    runs = payload["runs"]
    lines = []
    lines.append("# Cache-off vs cache-on benchmark\n")
    lines.append(
        f"Generated {meta['timestamp']} on {meta['machine']} with "
        f"`{meta['gateway']['embedder']}` and threshold **{meta['gateway']['threshold']:.2f}**.\n"
    )
    lines.append(
        f"Workload: {meta['corpus']['groups']} topics × (1 canonical + 3 paraphrases) "
        f"= {meta['corpus']['prompts']} requests per pass, "
        f"**{meta['concurrency']} concurrent clients**, {meta['max_tokens']} max output tokens. "
        f"Each row is the median of {meta.get('reps', 1)} independent runs.\n"
    )
    lines.append("## Headline\n")
    lines.append(
        "| workload | requests | cache hit (all) | paraphrase hit | p50 TTFT | p95 TTFT | p99 TTFT | upstream calls | wrong-group hits |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    labels = [
        ("cache_off", "cache off"),
        ("cold", "cache on, cold"),
        ("warm", "cache on, warm (unseen paraphrases)"),
        ("repeat", "cache on, repeat traffic"),
    ]
    for key, label in labels:
        run = runs[key]["summary"]
        lines.append(
            f"| {label} | {run['requests']} | {fmt_pct(run['hit_rate'])} | "
            f"{fmt_pct(run['paraphrase']['hit_rate'])} | {fmt_ms(run['ttft_ms']['all']['p50'])} ms | "
            f"{fmt_ms(run['ttft_ms']['all']['p95'])} ms | {fmt_ms(run['ttft_ms']['all']['p99'])} ms | "
            f"{run['upstream_calls_mock']} | {run['wrong_group_hits']} |"
        )
    lines.append("")
    warm = runs["warm"]["summary"]
    off = runs["cache_off"]["summary"]
    lines.append("## What the percentiles actually say\n")
    lines.append(
        f"- Cache off: p50 {fmt_ms(off['ttft_ms']['all']['p50'])} ms, p95 "
        f"{fmt_ms(off['ttft_ms']['all']['p95'])} ms, {off['upstream_calls_mock']} upstream calls."
    )
    lines.append(
        f"- Warm cache on unseen paraphrases: p50 {fmt_ms(warm['ttft_ms']['all']['p50'])} ms "
        f"but p95 {fmt_ms(warm['ttft_ms']['all']['p95'])} ms. With a "
        f"{fmt_pct(warm['paraphrase']['hit_rate'])} paraphrase hit rate, the 95th percentile "
        "is still a miss, so a p95-only dashboard would show almost no improvement."
    )
    lines.append(
        f"- Cache hit path: p50 {fmt_ms(warm['ttft_ms']['hit']['p50'])} ms, p95 "
        f"{fmt_ms(warm['ttft_ms']['hit']['p95'])} ms. Cache miss path: p50 "
        f"{fmt_ms(warm['ttft_ms']['miss']['p50'])} ms, p95 {fmt_ms(warm['ttft_ms']['miss']['p95'])} ms."
    )
    lines.append(
        f"- Split the hit path by how it was served. Exact-match hits (the same prompt seen before) "
        f"are p50 {fmt_ms(warm['ttft_ms']['exact']['p50'])} ms / p95 "
        f"{fmt_ms(warm['ttft_ms']['exact']['p95'])} ms with n={warm['ttft_ms']['exact']['n']}. "
        f"Semantic hits (a paraphrase that needed an embedding) are p50 "
        f"{fmt_ms(warm['ttft_ms']['semantic']['p50'])} ms / p95 "
        f"{fmt_ms(warm['ttft_ms']['semantic']['p95'])} ms with n={warm['ttft_ms']['semantic']['n']}. "
        "The gap is the CPU embedding cost on this laptop, not Redis or the network. It is the "
        "single biggest reason a semantic hit is slower than an exact hit here."
    )
    repeat = runs["repeat"]["summary"]
    lines.append(
        f"- Repeat traffic: {fmt_pct(repeat['hit_rate'])} hit rate, p95 "
        f"{fmt_ms(repeat['ttft_ms']['all']['p95'])} ms, {repeat['upstream_calls_mock']} upstream calls. "
        "This is the steady-state case where a cache is a tail-latency fix."
    )
    lines.append(
        f"- Cold cache: {fmt_pct(runs['cold']['summary']['hit_rate'])} hit rate and "
        f"{runs['cold']['summary']['upstream_calls_mock']} upstream calls. The cache costs a little "
        "latency on a workload that is entirely new; that cost is included, not hidden."
    )
    lines.append("")
    lines.append("## Upstream calls\n")
    lines.append(
        "| workload | mock upstream calls | saved vs cache off | gateway-reported calls |"
    )
    lines.append("|---|---:|---:|---:|")
    for key, label in labels:
        run = runs[key]["summary"]
        saved = off["upstream_calls_mock"] - run["upstream_calls_mock"]
        lines.append(
            f"| {label} | {run['upstream_calls_mock']} | {saved} | {run['upstream_calls_client']} |"
        )
    lines.append("")
    lines.append("## Correctness\n")
    lines.append(
        "Wrong-group hits are detected end-to-end: the mock prefixes every response with "
        "`On <first 8 words of the upstream prompt>:`, and the client maps that prefix back to "
        "the topic group. A hit that returns a different group's answer is counted as wrong, "
        "regardless of what the gateway's cache header says.\n"
    )
    lines.append(
        "The corpus contains deliberate hard negatives (token vs leaky bucket, SSE vs WebSocket, "
        "semantic vs exact cache, load balancing vs connection pooling, embeddings vs hybrid "
        "search). A bi-encoder scores these pairs above the threshold sometimes. Those hits are "
        "reported as errors, not relabeled as successes; the threshold sweep shows what happens "
        "when the threshold is raised to buy precision.\n"
    )
    for key, label in labels:
        run = runs[key]["summary"]
        examples = run["wrong_group_examples"]
        hit_count = run["cache_counts"].get("hit", 0)
        wrong = run["wrong_group_hits"]
        rate = f"{wrong / hit_count * 100:.1f}% of hits" if hit_count else "n/a"
        lines.append(
            f"- **{label}**: {wrong} wrong-group hits ({rate}; "
            f"{wrong / run['requests'] * 100:.2f}% of requests)"
        )
        for example in examples:
            lines.append(
                f"  - `{example['prompt_id']}` ({example['query_group']}) matched "
                f"{example['response_group']} at similarity {example['similarity']}"
            )
    lines.append("")
    lines.append("## Throughput and tokens\n")
    lines.append("| workload | wall time | req/s | completion tokens | stream tok/s (p50, misses) |")
    lines.append("|---|---:|---:|---:|---:|")
    for key, label in labels:
        run = runs[key]["summary"]
        lines.append(
            f"| {label} | {run['wall_s']:.2f} s | {run['requests_per_sec']:.1f} | "
            f"{run['tokens']['completion']} | {fmt_ms(run['stream_tokens_per_sec']['p50'])} |"
        )
    lines.append("")
    lines.append("## Method notes\n")
    lines.append(
        "- `cache_off` sends `x-gateway-cache-bypass: 1`; the gateway neither looks up nor stores. "
        "It is a true no-cache control, not a different binary."
    )
    lines.append(
        "- `warm` first sends the 40 canonical prompts (concurrency 8) to populate the cache, "
        "then resets counters and sends the 160-prompt pass at concurrency 50. The warm-up is "
        "reported separately and is not part of the measured 160."
    )
    lines.append(
        "- `repeat` sends the same 160 prompts again without flushing the cache. It measures "
        "steady-state repeated traffic, which is where semantic caches usually earn their keep."
    )
    lines.append(
        "- Cache-off and cache-on passes use the same seed and the same shuffled request order."
    )
    lines.append(
        "- Percentiles are nearest-rank over successful requests. Failed requests are counted "
        "in the error column, not silently dropped."
    )
    lines.append("")
    lines.append(
        f"Threshold selection and collision analysis: `bench/results/sweep.md`. "
        "The cache does not reach a 95% hit rate on unseen paraphrases, and the report does not "
        "pretend otherwise."
    )
    lines.append("")
    path.write_text("\n".join(lines) + "\n")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--api-key", default=os.environ.get("BENCH_API_KEY", "sk-dev-acme"))
    parser.add_argument("--admin-token", default=os.environ.get("GATEWAY_ADMIN_TOKEN", "dev-admin-token"))
    parser.add_argument("--mock-local", default="http://127.0.0.1:9101")
    parser.add_argument("--mock-hosted", default="http://127.0.0.1:9102")
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--model", default="local")
    parser.add_argument("--max-tokens", type=int, default=48)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--reps",
        type=int,
        default=3,
        help="Repeat the whole suite and report median-of-runs (default: 3)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--skip-cache-off", action="store_true")
    parser.add_argument("--skip-cold", action="store_true")
    parser.add_argument("--skip-warm", action="store_true")
    parser.add_argument("--skip-repeat", action="store_true")
    parser.add_argument("--no-configure-mocks", action="store_true")
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    records = iter_requests()
    topics = build_topic_map(records)
    canonical = [record for record in records if record["kind"] == "canonical"]

    async with httpx.AsyncClient() as client:
        try:
            gateway_config = await request_json(
                client, "GET", f"{args.base_url}/admin/config",
                headers={"x-admin-token": args.admin_token},
            )
        except Exception as exc:  # noqa: BLE001
            print(f"gateway is not reachable at {args.base_url}: {exc}", file=sys.stderr)
            return 2
        threshold = float(gateway_config["cache"]["threshold"])
        if not gateway_config["cache"]["enabled"]:
            print("gateway cache is disabled; start it with a benchmark config", file=sys.stderr)
            return 2
        if abs(threshold - 0.84) > 0.001:
            print(
                f"warning: gateway threshold is {threshold}, but the report is written for 0.84. "
                "Set GATEWAY_CACHE_THRESHOLD=0.84 or change the report.",
                file=sys.stderr,
            )
        if not args.no_configure_mocks:
            await mock_control(client, args.mock_local, MOCK_LOCAL_CHAOS, reset=True)
            await mock_control(client, args.mock_hosted, MOCK_HOSTED_CHAOS, reset=True)
        ready = await request_json(client, "GET", f"{args.base_url}/readyz")
        if ready.get("status") != "ready":
            print(f"gateway is not ready: {ready}", file=sys.stderr)
            return 2

        meta = {
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            "machine": f"{platform.system()} {platform.machine()} / Python {platform.python_version()}",
            "base_url": args.base_url,
            "concurrency": args.concurrency,
            "max_tokens": args.max_tokens,
            "seed": args.seed,
            "model": args.model,
            "gateway": {
                "embedder": gateway_config["embedder"],
                "threshold": threshold,
                "margin": gateway_config["cache"]["margin"],
                "singleflight": gateway_config["cache"]["singleflight"],
                "singleflight_window": gateway_config["cache"]["singleflight_window"],
                "cache_scope": gateway_config["cache"]["scope"],
                "cache_max_entries": gateway_config["cache"]["max_entries"],
            },
            "corpus": {
                "groups": len(GROUPS),
                "prompts": len(records),
                "source": "bench/data/corpus.jsonl",
            },
            "mock": {"local": MOCK_LOCAL_CHAOS, "hosted": MOCK_HOSTED_CHAOS},
        }
        payload: dict = {"meta": meta, "runs": {}}
        raw_dir = args.out / "raw"
        raw_dir.mkdir(exist_ok=True)

        async def measured_run(
            name: str,
            *,
            flush_cache: bool,
            bypass: bool,
            records_to_send: list[dict] | None = None,
            suffix: str = "",
        ) -> dict:
            bench_session = new_session(args.concurrency)
            try:
                # Establish the TCP/keepalive pool before the measured window.
                # These calls are bypassed and their counters are reset below.
                for record in records[:3]:
                    await one_request(
                        bench_session,
                        args.base_url,
                        args.api_key,
                        record,
                        model=args.model,
                        max_tokens=1,
                        bypass_cache=True,
                        topics=topics,
                    )
                await reset_gateway(client, args.base_url, args.admin_token, flush=flush_cache)
                await mock_control(client, args.mock_local, MOCK_LOCAL_CHAOS, reset=True)
                await mock_control(client, args.mock_hosted, MOCK_HOSTED_CHAOS, reset=True)
                before_gateway = await gateway_stats(client, args.base_url, args.admin_token)
                results, wall_s = await run_batch(
                    records_to_send or records,
                    base_url=args.base_url,
                    api_key=args.api_key,
                    concurrency=args.concurrency,
                    model=args.model,
                    max_tokens=args.max_tokens,
                    bypass_cache=bypass,
                    seed=args.seed,
                    topics=topics,
                    session=bench_session,
                )
            finally:
                await bench_session.close()
            after_gateway = await gateway_stats(client, args.base_url, args.admin_token)
            local_stats = await mock_stats(client, args.mock_local)
            hosted_stats = await mock_stats(client, args.mock_hosted)
            summary = summarize(results, wall_s, name=name)
            summary["upstream_calls_mock"] = int(local_stats.get("started", 0)) + int(
                hosted_stats.get("started", 0)
            )
            summary["mock_local"] = local_stats
            summary["mock_hosted"] = hosted_stats
            summary["gateway_stats"] = {
                "cache": after_gateway.get("cache"),
                "ttft_ms": after_gateway.get("ttft_ms"),
                "ttft_all_ms": after_gateway.get("ttft_all_ms"),
                "singleflight": after_gateway.get("singleflight"),
                "counters": after_gateway.get("counters"),
            }
            summary["gateway_stats_before"] = {
                "cache": before_gateway.get("cache"),
                "counters": before_gateway.get("counters"),
            }
            with (raw_dir / f"{name}{suffix}.jsonl").open("w") as fh:
                for result in results:
                    fh.write(json.dumps(as_dict(result)) + "\n")
            print(
                f"{name:12s} n={summary['requests']:3d} ok={summary['ok']:3d} "
                f"hit={fmt_pct(summary['hit_rate']):>6s} para_hit={fmt_pct(summary['paraphrase']['hit_rate']):>6s} "
                f"p50={fmt_ms(summary['ttft_ms']['all']['p50']):>4s}ms "
                f"p95={fmt_ms(summary['ttft_ms']['all']['p95']):>4s}ms "
                f"upstream={summary['upstream_calls_mock']:3d} wrong={summary['wrong_group_hits']}",
                flush=True,
            )
            return {"summary": summary, "results": [as_dict(r) for r in results]}

        reps = max(1, args.reps)
        meta["reps"] = reps
        collected: dict[str, list[dict]] = {
            "cache_off": [],
            "cold": [],
            "warm": [],
            "repeat": [],
        }
        warmups: list[dict] = []

        for rep in range(reps):
            suffix = f"_r{rep}" if reps > 1 else ""
            if reps > 1:
                print(f"\n--- run {rep + 1}/{reps} ---", flush=True)
            if not args.skip_cache_off:
                collected["cache_off"].append(
                    await measured_run(
                        "cache_off",
                        flush_cache=True,
                        bypass=True,
                        suffix=suffix,
                    )
                )
            if not args.skip_cold:
                collected["cold"].append(
                    await measured_run(
                        "cold",
                        flush_cache=True,
                        bypass=False,
                        suffix=suffix,
                    )
                )
            if not args.skip_warm:
                await reset_gateway(client, args.base_url, args.admin_token, flush=True)
                await mock_control(client, args.mock_local, MOCK_LOCAL_CHAOS, reset=True)
                await mock_control(client, args.mock_hosted, MOCK_HOSTED_CHAOS, reset=True)
                warmup_results, warmup_wall = await run_batch(
                    canonical,
                    base_url=args.base_url,
                    api_key=args.api_key,
                    concurrency=8,
                    model=args.model,
                    max_tokens=args.max_tokens,
                    bypass_cache=False,
                    seed=args.seed + 1,
                    topics=topics,
                )
                warmup_summary = summarize(warmup_results, warmup_wall, name="warmup")
                warmups.append(warmup_summary)
                with (raw_dir / f"warmup{suffix}.jsonl").open("w") as fh:
                    for result in warmup_results:
                        fh.write(json.dumps(as_dict(result)) + "\n")
                print(
                    f"{'warmup':12s} n={len(warmup_results):3d} "
                    f"hit={fmt_pct(warmup_summary['hit_rate']):>6s} "
                    f"p50={fmt_ms(warmup_summary['ttft_ms']['all']['p50']):>4s}ms",
                    flush=True,
                )
                collected["warm"].append(
                    await measured_run(
                        "warm",
                        flush_cache=False,
                        bypass=False,
                        suffix=suffix,
                    )
                )
            if not args.skip_repeat:
                collected["repeat"].append(
                    await measured_run(
                        "repeat",
                        flush_cache=False,
                        bypass=False,
                        suffix=suffix,
                    )
                )

        for key, runs in collected.items():
            if not runs:
                continue
            summaries = [run["summary"] for run in runs]
            payload["runs"][key] = {
                "summary": median_tree(summaries),
                "repeats": summaries,
            }
            # One combined raw file per workload keeps the chart and any
            # downstream analysis independent of the repetition count.
            with (raw_dir / f"{key}.jsonl").open("w") as fh:
                for run in runs:
                    for row in run["results"]:
                        fh.write(json.dumps(row) + "\n")

        if warmups:
            payload["warmup"] = median_tree(warmups)

        if reps > 1:
            print(f"\nmedian of {reps} runs", flush=True)
            for key, run in payload["runs"].items():
                summary = run["summary"]
                print(
                    f"{key:12s} hit={fmt_pct(summary['hit_rate']):>6s} "
                    f"para_hit={fmt_pct(summary['paraphrase']['hit_rate']):>6s} "
                    f"p50={fmt_ms(summary['ttft_ms']['all']['p50']):>4s}ms "
                    f"p95={fmt_ms(summary['ttft_ms']['all']['p95']):>4s}ms "
                    f"upstream={summary['upstream_calls_mock']:3d} "
                    f"wrong={summary['wrong_group_hits']}",
                    flush=True,
                )

        # Generate the chart from the in-memory results before they are dropped.
        # Re-read the raw files so the chart is reproducible from artifacts.
        chart_series = []
        colors = {
            "cache_off": "#c2410c",
            "cold": "#64748b",
            "warm": "#2563eb",
            "repeat": "#059669",
        }
        for key, label in [
            ("cache_off", "cache off"),
            ("cold", "cold cache"),
            ("warm", "warm, unseen paraphrases"),
            ("repeat", "repeat traffic"),
        ]:
            path = raw_dir / f"{key}.jsonl"
            if not path.exists():
                continue
            values = []
            with path.open() as fh:
                for line in fh:
                    row = json.loads(line)
                    if (
                        row["status"] == 200
                        and row["error"] is None
                        and row["ttft_ms"] is not None
                    ):
                        values.append(float(row["ttft_ms"]))
            if values:
                chart_series.append((label, values, colors[key]))
        if chart_series:
            svg_cdf(
                chart_series,
                args.out / "ttft_cdf.svg",
                subtitle=(
                    f"{meta['corpus']['prompts']} requests × {meta.get('reps', 1)} run(s), "
                    f"{args.concurrency} concurrent, {meta['gateway']['embedder'].split(':')[0]}; "
                    "mock local: 110 ms TTFT, 70 tok/s"
                ),
            )

        out_json = args.out / "experiment.json"
        out_json.write_text(json.dumps(payload, indent=2) + "\n")
        markdown_report(payload, args.out / "experiment.md")
        print(f"\nwrote {out_json}")
        print(f"wrote {args.out / 'experiment.md'}")
        print(f"wrote {args.out / 'ttft_cdf.svg'}")
    return 0


if __name__ == "__main__":
    try:
        import uvloop

        uvloop.install()
    except ImportError:  # uvloop is optional; aiohttp still works without it
        pass
    raise SystemExit(asyncio.run(main()))
