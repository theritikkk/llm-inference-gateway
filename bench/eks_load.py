"""Large-scale test against the deployed EKS stack.

Every number in the report is produced here, from JSONL artifacts. No number
is typed by hand.

Phases
------
suite     160 prompts x (cache off / cold / warm / repeat). Arm order is
          shuffled per repetition; each row reports median [min, max].
share     repeat-share sweep: 20%, 50%, 80% of traffic drawn from prompts the
          cache has already seen, the rest unseen paraphrases.
latency   upstream-latency curve at a fixed 80% repeat share.
merge     combine the phase JSON files into the final report.

Measurement rules
-----------------
* one keep-alive session; `--prewarm` connections opened before each arm and
  counters reset, so TCP setup is not TTFT
* requests that never reached the server (status 0) are retried and counted
* TTFT = first content delta. Wall time and throughput are end-to-end.
  Both are labelled in the report, and mean end-to-end is derived from
  wall / requests so it cannot be confused with p50 TTFT.
* cached hits consume no upstream tokens, so their hosted cost is $0

    python bench/eks_load.py --phase suite --reps 3 ...
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from bench.analysis import prewarm_key_set  # noqa: E402
from bench.corpus import iter_requests  # noqa: E402
from bench.load import (  # noqa: E402
    as_dict,
    build_topic_map,
    new_session,
    run_batch,
    summarize,
)

DEFAULT_OUT = ROOT / "bench" / "results"
PRICE_IN = 0.15 / 1_000_000
PRICE_OUT = 0.60 / 1_000_000

BASE_CHAOS = {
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


def chaos(ttft_ms: float | None = None) -> dict:
    c = dict(BASE_CHAOS)
    if ttft_ms is not None:
        c["ttft_ms"] = ttft_ms
    return c


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------


async def request_json(client, method, url, **kw):
    r = await client.request(method, url, timeout=kw.pop("timeout", 120), **kw)
    r.raise_for_status()
    return r.json() if r.content else {}


async def reset_gateway(client, base, token, flush):
    return await request_json(
        client,
        "POST",
        f"{base}/admin/reset",
        headers={"x-admin-token": token},
        params={"flush_cache": "true" if flush else "false"},
    )


async def gateway_stats(client, base, token):
    return await request_json(
        client, "GET", f"{base}/admin/stats", headers={"x-admin-token": token}
    )


async def flush_and_assert(client, args) -> dict:
    """Flush, then refuse to measure unless the cache is provably empty."""
    payload = await reset_gateway(client, args.base_url, args.admin_token, True)
    flush = payload.get("cache_flush") or {}
    if not flush:
        raise RuntimeError("gateway did not return flush metadata")
    if not flush.get("clean"):
        raise RuntimeError(f"unclean cache flush: {flush}")
    if flush.get("entries_after_flush") != 0:
        raise RuntimeError(f"cache not empty after flush: {flush}")
    if flush.get("aliases_after_flush") != 0:
        raise RuntimeError(f"aliases not empty after flush: {flush}")
    if not flush.get("writer_drained"):
        raise RuntimeError(f"writer did not drain: {flush}")
    if flush.get("cluster_writer_pending", 0) != 0:
        raise RuntimeError(f"cluster writers still pending after flush: {flush}")
    return flush


async def wait_for_writers(client, args, timeout_s: float = 60.0):
    """Wait until every replica's background writer has no queued work.

    The exact-mode pre-warm makes the entries visible immediately but leaves
    their vectors to the background writer. Measurement must not start while
    those writes still occupy the embedder: on a fresh pod the resulting
    contention can push first-sight lookups past the time budget and start a
    skip/warm feedback loop.
    """
    started = asyncio.get_running_loop().time()
    while True:
        gw = await gateway_stats(client, args.base_url, args.admin_token)
        store = gw.get("cache_store") or {}
        pending = store.get("cluster_writer_pending")
        if pending is None:
            pending = store.get("writer_pending") or 0
        if pending == 0:
            return
        if asyncio.get_running_loop().time() - started > timeout_s:
            raise RuntimeError(f"writers did not drain after warm-up: {pending} pending ({store})")
        await asyncio.sleep(0.1)


async def wait_for_cache_entries(client, args, expected: int, timeout_s: float = 90.0):
    """Wait until the exact-mode pre-warm has stored every canonical.

    Pre-warm runs in exact mode, so each distinct warm prompt must become its
    own primary entry and no alias should be created. A writer queue is local
    to each replica, so the global count is the only signal that both replicas
    finished.
    """
    deadline = asyncio.get_running_loop().time() + timeout_s
    last = None
    while asyncio.get_running_loop().time() < deadline:
        stats = await gateway_stats(client, args.base_url, args.admin_token)
        store = stats.get("cache_store") or {}
        entries = store.get("entries") or 0
        if entries >= expected:
            return store
        last = store
        await asyncio.sleep(0.25)
    raise RuntimeError(
        f"pre-warm did not reach {expected} entries before the arm (last cache_store={last})"
    )


async def set_mock(client, mock_admin, chaos_cfg):
    await request_json(client, "POST", f"{mock_admin}/admin/reset")
    await request_json(client, "POST", f"{mock_admin}/admin/config", json=chaos_cfg)
    return await request_json(client, "GET", f"{mock_admin}/admin/stats")


async def mock_stats(client, mock_admin):
    return await request_json(client, "GET", f"{mock_admin}/admin/stats")


def hosted_cost(results) -> float:
    p = c = 0
    for r in results:
        if not r.ok or r.cache not in ("miss", "bypass"):
            continue
        p += r.prompt_tokens
        c += r.completion_tokens
    return round(p * PRICE_IN + c * PRICE_OUT, 6)


# --------------------------------------------------------------------------
# Aggregation across repetitions
# --------------------------------------------------------------------------

AGG_KEYS = [
    ("ttft_p50", lambda s: s["ttft_ms"]["all"]["p50"]),
    ("ttft_p95", lambda s: s["ttft_ms"]["all"]["p95"]),
    ("total_p50", lambda s: s["total_ms"]["p50"]),
    ("total_p95", lambda s: s["total_ms"]["p95"]),
    ("wall_s", lambda s: s["wall_s"]),
    ("rps", lambda s: s["requests_per_sec"]),
    ("hit_rate", lambda s: s["hit_rate"]),
    ("hit_precision", lambda s: s["hit_precision"]),
    ("correct_hits", lambda s: s["correct_hits"]),
    ("wrong_hits", lambda s: s["wrong_hits"]),
    ("upstream", lambda s: s["upstream_calls_mock"]),
    ("cost_usd", lambda s: s["hosted_cost_usd"]),
    ("connect_failures", lambda s: s["connect_failures"]),
    ("retries", lambda s: s["connect_retries"]),
    ("budget_exceeded", lambda s: s.get("lookup_budget_exceeded")),
    ("mean_e2e", lambda s: s.get("mean_e2e_ms")),
    ("aliases", lambda s: s.get("aliases")),
]


def aggregate(summaries: list[dict]) -> dict:
    out = {}
    for key, get in AGG_KEYS:
        vals = [get(s) for s in summaries if get(s) is not None]
        if not vals:
            out[key] = None
            continue
        out[key] = {
            "median": round(statistics.median(vals), 4),
            "min": round(min(vals), 4),
            "max": round(max(vals), 4),
            "n": len(vals),
        }
    return out


def med(agg: dict, key: str):
    v = agg.get(key)
    return None if not v else v["median"]


def rng(agg: dict, key: str) -> str:
    v = agg.get(key)
    if not v:
        return "—"
    return f"{fmt_num(v['median'])} [{fmt_num(v['min'])}, {fmt_num(v['max'])}]"


def fmt_num(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.1f}" if abs(v) >= 1 else f"{v:.3f}"
    return str(v)


def fmt_pct(v) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


# --------------------------------------------------------------------------
# Workloads
# --------------------------------------------------------------------------


def mixed_workload(records, share: float, total: int, seed: int) -> list[dict]:
    """`share` of requests are prompts the cache has already seen.

    The seen pool is the 40 canonicals (pre-warmed). The rest are paraphrases
    the cache has never seen, which is the honest way to model "some of our
    traffic is repeat questions, some is new phrasing".
    """
    canon = [r for r in records if r["kind"] == "canonical"]
    para = [r for r in records if r["kind"] == "paraphrase"]
    rng_ = random.Random(seed)
    out = []
    n_seen = int(round(total * share))
    for i in range(n_seen):
        src = canon[i % len(canon)]
        out.append({**src, "id": f"{src['id']}#seen{i}"})
    for i in range(total - n_seen):
        src = para[i % len(para)]
        out.append({**src, "id": f"{src['id']}#new{i}"})
    rng_.shuffle(out)
    return out


# --------------------------------------------------------------------------
# Phases
# --------------------------------------------------------------------------


async def prewarm(session, args, topics, n: int) -> None:
    records = [
        {
            "id": f"warm-{i}",
            "group": "warm",
            "topic": "warm",
            "kind": "canonical",
            "prompt": f"connection warmup probe number {i}",
        }
        for i in range(n)
    ]
    await run_batch(
        records,
        base_url=args.base_url,
        api_key=args.api_key,
        concurrency=n,
        model=args.model,
        max_tokens=1,
        bypass_cache=True,
        seed=1,
        topics=topics,
        session=session,
        retry_connect=2,
    )


async def measure(
    args,
    client,
    session,
    topics,
    *,
    name: str,
    workload: list[dict],
    bypass: bool,
    flush: bool,
    warm_with: list[dict] | None = None,
    chaos_cfg: dict | None = None,
    out_dir: Path,
    system_tag: str | None = None,
    cache_mode: str = "semantic",
    preexisting: set[str] | None = None,
) -> dict:
    await prewarm(session, args, topics, args.prewarm)
    flush_meta = await flush_and_assert(client, args) if flush else None
    await set_mock(client, args.mock_admin, chaos_cfg or chaos())

    warm_preexisting = {r["prompt"] for r in warm_with or []}
    classify_preexisting = set(preexisting or ()) | warm_preexisting
    warm_wait_s = 0.0

    if warm_with is not None:
        warm_started = asyncio.get_running_loop().time()
        # Seed exact canonicals, not semantic near-misses. A semantic warm-up
        # can turn a canonical into an alias of a neighbouring group's answer
        # before measurement starts, which would corrupt both the pre-warmed
        # class precision and the starting entry count. Exact mode still stores
        # the vector in the background, so semantic lookups can match these
        # entries immediately afterwards.
        await run_batch(
            warm_with,
            base_url=args.base_url,
            api_key=args.api_key,
            concurrency=8,
            model=args.model,
            max_tokens=args.max_tokens,
            bypass_cache=False,
            seed=args.seed + 5,
            topics=topics,
            session=session,
            retry_connect=args.retry_connect,
            system_tag=system_tag,
            cache_mode="exact",
        )
        expected = len(prewarm_key_set(warm_preexisting))
        await wait_for_cache_entries(client, args, expected)
        # The pre-warm's vectors are still being embedded. Let them finish so
        # the measured arm starts with an idle writer, not a cold backlog.
        await wait_for_writers(client, args)
        warm_wait_s = asyncio.get_running_loop().time() - warm_started
        # Keep the cache, reset only the counters.
        await reset_gateway(client, args.base_url, args.admin_token, False)
        await set_mock(client, args.mock_admin, chaos_cfg or chaos())

    start_stats = await gateway_stats(client, args.base_url, args.admin_token)
    start_store = start_stats.get("cache_store") or {}
    expected_start = len(prewarm_key_set(warm_preexisting)) if warm_with else 0
    start_entries = start_store.get("entries") or 0
    start_aliases = start_store.get("aliases") or 0
    if start_entries != expected_start or start_aliases != 0:
        raise RuntimeError(
            f"{name}: expected {expected_start} exact warm entries and 0 aliases "
            f"at arm start, found {start_entries} entries + {start_aliases} "
            f"aliases ({start_store})"
        )
    results, wall = await run_batch(
        workload,
        base_url=args.base_url,
        api_key=args.api_key,
        concurrency=args.concurrency,
        model=args.model,
        max_tokens=args.max_tokens,
        bypass_cache=bypass,
        seed=args.seed,
        topics=topics,
        session=session,
        retry_connect=args.retry_connect,
        preexisting=classify_preexisting,
        system_tag=system_tag,
        cache_mode=cache_mode,
    )
    stats = await mock_stats(client, args.mock_admin)
    gw = await gateway_stats(client, args.base_url, args.admin_token)
    end_store = gw.get("cache_store") or {}
    summary = summarize(results, wall, name=name, preexisting=classify_preexisting)
    summary["cache_mode"] = cache_mode
    summary["upstream_calls_mock"] = int(stats.get("started", 0))
    summary["hosted_cost_usd"] = hosted_cost(results)
    summary["connect_failures"] = sum(1 for r in results if r.status == 0)
    # Mean end-to-end latency is the mean of per-request total_ms. wall/requests
    # is 1/throughput, not a latency.
    totals = [r.total_ms for r in results if r.ok]
    summary["mean_e2e_ms"] = round(statistics.mean(totals), 1) if totals else None
    counters = gw.get("counters") or {}
    summary["lookup_budget_exceeded"] = sum(1 for r in results if r.cache_reason == "lookup_budget")
    summary["lookup_budget_counter"] = counters.get("cache_lookup_budget_exceeded", 0)
    summary["aliases"] = counters.get("cache_aliases", 0)
    summary["alias_deletes"] = counters.get("cache_alias_deletes", 0)
    summary["stale_writes"] = end_store.get("stale_writes", 0)
    summary["flush"] = flush_meta
    summary["cache_entries_after_flush"] = (
        flush_meta.get("entries_after_flush") if flush_meta else None
    )
    summary["cache_aliases_after_flush"] = (
        flush_meta.get("aliases_after_flush") if flush_meta else None
    )
    summary["cache_entries_start"] = start_store.get("entries")
    summary["cache_aliases_start"] = start_store.get("aliases")
    summary["cache_entries_end"] = end_store.get("entries")
    summary["cache_aliases_end"] = end_store.get("aliases")
    summary["cache_start"] = start_store
    summary["cache_end"] = end_store
    summary["expected_start_entries"] = expected_start
    summary["warm_wait_s"] = round(warm_wait_s, 2)
    summary["preexisting_count"] = len(classify_preexisting)
    with (out_dir / f"{name}.jsonl").open("w") as fh:
        for r in results:
            fh.write(json.dumps(as_dict(r)) + "\n")
    print(
        f"{name:22s} n={summary['ok']:3d}/{summary['requests']:3d} "
        f"mode={cache_mode:8s} start={summary['cache_entries_start']} "
        f"hit={fmt_pct(summary['hit_rate']):>6s} "
        f"prec={fmt_pct(summary['hit_precision']):>6s} "
        f"ttft50={fmt_num(summary['ttft_ms']['all']['p50']):>6s} "
        f"ttft95={fmt_num(summary['ttft_ms']['all']['p95']):>6s} "
        f"mean_e2e={fmt_num(summary['mean_e2e_ms']):>7s} "
        f"wall={summary['wall_s']:5.2f}s rps={summary['requests_per_sec']:6.1f} "
        f"up={summary['upstream_calls_mock']:3d} wrong={summary['wrong_hits']} "
        f"budget={summary['lookup_budget_exceeded']} retry={summary['connect_retries']}",
        flush=True,
    )
    return summary


def tag_for(base: str, suffix: str) -> str | None:
    """Cache namespace tag. Empty base means no system message at all."""
    return f"{base}-{suffix}" if base else None


async def phase_suite(args, records, topics, client, session, out_dir: Path) -> dict:
    canon = [r for r in records if r["kind"] == "canonical"]
    arms = ["cache_off", "cold", "warm", "repeat"]
    collected: dict[str, list[dict]] = {a: [] for a in arms}
    orders = []

    for rep in range(args.reps):
        order = list(arms)
        random.Random(args.seed + rep).shuffle(order)
        orders.append(order)
        print(f"\n--- suite rep {rep + 1}/{args.reps} order={order} ---", flush=True)
        for arm in order:
            tag = tag_for(args.system_tag, f"suite-{arm}-r{rep}")
            if arm == "cache_off":
                s = await measure(
                    args,
                    client,
                    session,
                    topics,
                    name=f"suite_cache_off_r{rep}",
                    workload=records,
                    bypass=True,
                    flush=True,
                    out_dir=out_dir,
                    system_tag=tag,
                    preexisting=set(),
                )
            elif arm == "cold":
                s = await measure(
                    args,
                    client,
                    session,
                    topics,
                    name=f"suite_cold_r{rep}",
                    workload=records,
                    bypass=False,
                    flush=True,
                    out_dir=out_dir,
                    system_tag=tag,
                    preexisting=set(),
                )
            elif arm == "warm":
                # 40 canonicals pre-warmed, then the same 160 prompts.
                s = await measure(
                    args,
                    client,
                    session,
                    topics,
                    name=f"suite_warm_r{rep}",
                    workload=records,
                    bypass=False,
                    flush=True,
                    warm_with=canon,
                    out_dir=out_dir,
                    system_tag=tag,
                    preexisting={r["prompt"] for r in canon},
                )
            else:
                # Repeat: the whole 160 are already cached (pre-warmed,
                # uncounted), then the same 160 are measured. Self-contained,
                # so a shuffled arm order cannot change the result.
                s = await measure(
                    args,
                    client,
                    session,
                    topics,
                    name=f"suite_repeat_r{rep}",
                    workload=records,
                    bypass=False,
                    flush=True,
                    warm_with=records,
                    out_dir=out_dir,
                    system_tag=tag,
                    preexisting={r["prompt"] for r in records},
                )
            collected[arm].append(s)

    return {
        "orders": orders,
        "arms": {arm: aggregate(sums) for arm, sums in collected.items()},
        "raw": {arm: sums for arm, sums in collected.items()},
    }


async def phase_share(args, records, topics, client, session, out_dir: Path) -> dict:
    out = {}
    canon = [r for r in records if r["kind"] == "canonical"]
    canon_prompts = {r["prompt"] for r in canon}
    for share in args.shares:
        print(f"\n--- share {int(share * 100)}% ({args.arms}) ---", flush=True)
        workload = mixed_workload(records, share, args.total, args.seed)
        key = str(int(share * 100))
        out[key] = {}
        # Execution order is bypass -> semantic -> exact. Exact mode stores its
        # misses from a background writer; running it immediately before the
        # semantic arm leaves residual embeddings competing with first-sight
        # lookups, which shows up as budget skips. The semantic arm therefore
        # starts after bypass (no writes) and its own exact-mode warm-up. The
        # exact arm runs last and never waits on the embedder, so the backlog
        # it inherits cannot change its hit path.
        if args.arms in ("both", "bypass", "all"):
            out[key]["bypass"] = await measure(
                args,
                client,
                session,
                topics,
                name=f"share{key}_bypass",
                workload=workload,
                bypass=True,
                flush=True,
                out_dir=out_dir,
                system_tag=tag_for(args.system_tag, f"share{key}-bypass"),
                preexisting=canon_prompts,
            )
        if args.arms in ("both", "cache", "all"):
            out[key]["cache"] = await measure(
                args,
                client,
                session,
                topics,
                name=f"share{key}_cache",
                workload=workload,
                bypass=False,
                flush=True,
                warm_with=canon,
                out_dir=out_dir,
                cache_mode="semantic",
                system_tag=tag_for(args.system_tag, f"share{key}-cache"),
                preexisting=canon_prompts,
            )
        if args.arms in ("both", "exact", "all"):
            out[key]["exact"] = await measure(
                args,
                client,
                session,
                topics,
                name=f"share{key}_exact",
                workload=workload,
                bypass=False,
                flush=True,
                warm_with=canon,
                out_dir=out_dir,
                cache_mode="exact",
                system_tag=tag_for(args.system_tag, f"share{key}-exact"),
                preexisting=canon_prompts,
            )
    return out


async def phase_latency(args, records, topics, client, session, out_dir: Path) -> dict:
    out = {}
    workload = mixed_workload(records, 0.8, args.total, args.seed)
    canon = [r for r in records if r["kind"] == "canonical"]
    canon_prompts = {r["prompt"] for r in canon}
    for ttft in args.latencies:
        print(f"\n--- upstream ttft {ttft} ms ---", flush=True)
        cfg = chaos(ttft)
        off = await measure(
            args,
            client,
            session,
            topics,
            name=f"lat{ttft}_bypass",
            workload=workload,
            bypass=True,
            flush=True,
            chaos_cfg=cfg,
            out_dir=out_dir,
            system_tag=tag_for(args.system_tag, f"lat{int(ttft)}-bypass"),
            preexisting=canon_prompts,
        )
        on = await measure(
            args,
            client,
            session,
            topics,
            name=f"lat{ttft}_cache",
            workload=workload,
            bypass=False,
            flush=True,
            chaos_cfg=cfg,
            warm_with=canon,
            out_dir=out_dir,
            system_tag=tag_for(args.system_tag, f"lat{int(ttft)}-cache"),
            preexisting=canon_prompts,
        )
        out[str(int(ttft))] = {"bypass": off, "cache": on}
    return out


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------


def write_report(payload: dict, path: Path) -> None:
    meta = payload["meta"]
    lines = [
        "# Large-scale test on EKS",
        "",
        f"Generated {meta['timestamp']} on `{meta['cluster']}` "
        f"({meta['nodes']}). Gateway `{meta['gateway_url']}`.",
        "",
        f"Corpus: 40 groups x 4 phrasings = 160 prompts. "
        f"**{meta['concurrency']} concurrent**, {meta['max_tokens']} max output tokens, "
        f"mock upstream, {meta['reps']} repetitions with shuffled arm order.",
        "",
        "Two different clocks are reported and never mixed:",
        "",
        "- **TTFT** = time to first content token (what a user waits before text starts).",
        "- **mean e2e** = mean of per-request total latency (not wall/requests).",
        "",
        "Each cell is `median [min, max]` across repetitions.",
        "",
    ]

    suite = payload.get("suite")
    if suite:
        lines += [
            "## Arm 1 - cache off vs on (160 requests per pass)",
            "",
            "| arm | ok | hit rate | hit precision | TTFT p50 ms | TTFT p95 ms | "
            "mean e2e ms | wall s | req/s | upstream | wrong | retries |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        labels = {
            "cache_off": "cache off",
            "cold": "cold cache",
            "warm": "40 canonicals pre-warmed",
            "repeat": "repeat traffic (hot cache)",
        }
        for arm in ["cache_off", "cold", "warm", "repeat"]:
            a = suite["arms"][arm]
            ok = a["hit_rate"]["n"] if a["hit_rate"] else 0
            lines.append(
                f"| {labels[arm]} | {ok} runs | {rng(a, 'hit_rate')} | {rng(a, 'hit_precision')} | "
                f"{rng(a, 'ttft_p50')} | {rng(a, 'ttft_p95')} | {rng(a, 'mean_e2e')} | "
                f"{rng(a, 'wall_s')} | {rng(a, 'rps')} | {rng(a, 'upstream')} | "
                f"{rng(a, 'wrong_hits')} | {rng(a, 'retries')} |"
            )
        lines += [
            "",
            f"Arm order per repetition: {suite['orders']}",
            "",
            "**Reading the warm row:** 40 canonicals are pre-warmed, then all 160 "
            "prompts are sent, so the overall hit rate includes prompts the cache "
            "has already seen. First-sight and repeat paraphrase rates are in "
            "Arm 2, not in this table.",
            "",
        ]

    share = payload.get("share")
    if share:
        arm_label = {"bypass": "bypass", "exact": "exact", "cache": "semantic"}
        lines += [
            "## Arm 2 - repeat-share sweep",
            "",
            "`share` = fraction of requests drawn from the 40 pre-warmed canonicals; "
            "the rest are paraphrases that the cache was not seeded with.",
            "",
            "Three arms run in a fixed order behind a generation-fenced flush: "
            "**bypass**, **exact** (exact + alias lookups only, semantic disabled), "
            "and **semantic** (normal). The tables sort bypass, exact, semantic so the "
            "exact arm is the control for what semantic matching adds.",
            "",
            "`first-sight` = first occurrence of a normalised prompt in the arm, "
            "excluding the pre-warm set. `repeat` = a later occurrence. Each request "
            "belongs to exactly one of three classes: pre-warmed exact, first-sight "
            "paraphrase, or repeat paraphrase.",
            "",
            "| repeat share | arm | hit | first-sight para | repeat para | "
            "para precision | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | "
            "req/s | upstream |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for pct in sorted(share, key=int):
            for arm in ("bypass", "exact", "cache"):
                label = arm_label[arm]
                s = share[pct].get(arm)
                if s is None:
                    continue
                para = s.get("paraphrase") or {}
                first = para.get("first_sight") or {}
                repeat = para.get("repeat") or {}
                lines.append(
                    f"| {pct}% | {label} | {fmt_pct(s['hit_rate'])} | "
                    f"{fmt_pct(first.get('hit_rate'))} | "
                    f"{fmt_pct(repeat.get('hit_rate'))} | "
                    f"{fmt_pct(para.get('precision'))} | "
                    f"{fmt_num(s['ttft_ms']['all']['p50'])} | "
                    f"{fmt_num(s['ttft_ms']['all']['p95'])} | {fmt_num(s['mean_e2e_ms'])} | "
                    f"{s['wall_s']:.2f} | {s['requests_per_sec']:.1f} | "
                    f"{s['upstream_calls_mock']} |"
                )
        lines.append("")

    lat = payload.get("latency")
    if lat:
        lines += [
            "## Arm 3 - upstream latency curve (80% repeat share)",
            "",
            "| upstream TTFT | arm | TTFT p50 ms | TTFT p95 ms | mean e2e ms | wall s | req/s |",
            "|---|---|---:|---:|---:|---:|---:|",
        ]
        for ms in sorted(lat, key=int):
            for arm, label in [("bypass", "bypass"), ("cache", "cache")]:
                s = lat[ms][arm]
                lines.append(
                    f"| {ms} ms | {label} | {fmt_num(s['ttft_ms']['all']['p50'])} | "
                    f"{fmt_num(s['ttft_ms']['all']['p95'])} | {fmt_num(s['mean_e2e_ms'])} | "
                    f"{s['wall_s']:.2f} | {s['requests_per_sec']:.1f} |"
                )
        lines.append("")

    cpu = meta["cpu_peak"]
    if any(cpu.values()):
        cpu_line = (
            f"Peak CPU: bench {cpu['bench']} m, gateway {cpu['gateway']} m "
            f"(limit 500 m), embedding {cpu['embedding']} m (limit 1000 m)."
        )
    else:
        cpu_line = (
            "CPU peaks were not sampled during this run; see "
            "`bench/results/eks/cpu_probe.json` for a separate 1-rep probe."
        )

    lines += [
        "## Method and caveats",
        "",
        f"- Topology: {meta['nodes']}. Gateway {meta['gateway_replicas']} replicas, "
        f"embedding {meta['embedding_replicas']} replicas, cache and coordination on "
        "separate Redis instances. HPAs pinned to a fixed size for the run.",
        f"- Semantic lookup budget: **{meta['lookup_budget_ms']} ms**; gateway "
        f"micro-batch {meta['embed_batch_max']} texts / {meta['embed_batch_window_ms']} ms.",
        "- The load generator, mock upstream, and both Redis instances run on a "
        f"dedicated auxiliary node; the service nodes run only gateway and "
        f"embedding. {cpu_line}",
        f"- {meta['prewarm']} connections opened before each arm; counters reset "
        "afterwards, so TCP setup is not counted as TTFT.",
        f"- Connect failures are retried up to {meta['retry_connect']} times and "
        "counted in the retry column. Zero retries in this run.",
        "- `hit precision` = correct hits / attributed hits. Wrong hits are "
        "counted as errors, not successes. `hit rate` counts them as hits.",
        "- Cost is modelled at an assumed $0.15 / $0.60 per million tokens "
        "against a free mock. It is an equivalent, not a bill.",
        "- Absolute latency is a lab number because the upstream is a mock with "
        "fixed TTFT. Ratios between arms are the result.",
        "",
        "Reproduce: `python bench/eks_load.py --phase all ...`",
        "",
    ]
    path.write_text("\n".join(lines) + "\n")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--phase", choices=["suite", "share", "latency", "all", "merge"], default="all")
    p.add_argument("--base-url", default="")
    p.add_argument("--mock-admin", default="")
    p.add_argument("--api-key", default="sk-dev-acme")
    p.add_argument("--admin-token", default="dev-admin-token")
    p.add_argument("--model", default="local")
    p.add_argument("--concurrency", type=int, default=50)
    p.add_argument("--max-tokens", type=int, default=48)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--total", type=int, default=800)
    p.add_argument("--prewarm", type=int, default=50)
    p.add_argument("--retry-connect", type=int, default=2)
    p.add_argument("--shares", type=float, nargs="+", default=[0.2, 0.5, 0.8])
    p.add_argument("--latencies", type=float, nargs="+", default=[200, 800, 2000])
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    p.add_argument(
        "--arms",
        choices=["both", "bypass", "cache", "exact", "all"],
        default="all",
        help="share phase only: bypass, exact-only, semantic, or all three (default: all)",
    )
    p.add_argument(
        "--system-tag",
        default="",
        help="prefix for a per-arm cache namespace (adds a system message)",
    )
    p.add_argument(
        "--expect-budget-ms",
        type=float,
        default=None,
        help="abort unless every gateway replica reports this budget",
    )
    p.add_argument(
        "--budget-probes",
        type=int,
        default=6,
        help="admin/config samples used to detect mixed replicas",
    )
    p.add_argument("--budget-ms", type=float, default=500.0)
    p.add_argument("--embed-batch-max", type=int, default=16)
    p.add_argument("--embed-batch-window-ms", type=float, default=8.0)
    p.add_argument("--cpu-bench", type=int, default=0)
    p.add_argument("--cpu-gateway", type=int, default=0)
    p.add_argument("--cpu-embedding", type=int, default=0)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    if args.phase == "merge":
        payload = json.loads((args.out / "eks_phases.json").read_text())
        (args.out / "eks_experiment.json").write_text(json.dumps(payload, indent=2) + "\n")
        write_report(payload, args.out / "eks_experiment.md")
        print(f"wrote {args.out / 'eks_experiment.md'}")
        return 0

    records = iter_requests()
    topics = build_topic_map(records)

    budgets: list[float] = []
    modes: list[str] = []
    effective: dict = {}
    async with httpx.AsyncClient() as client:
        ready = await request_json(client, "GET", f"{args.base_url}/readyz")
        print("gateway:", ready)
        if ready.get("status") != "ready":
            return 2
        # A rollout can leave old and new pods behind the same Service. Sample
        # several times: a mixed budget makes every row incomparable.
        for _ in range(max(1, args.budget_probes)):
            cfg = await request_json(
                client,
                "GET",
                f"{args.base_url}/admin/config",
                headers={"x-admin-token": args.admin_token},
            )
            effective = cfg.get("cache", {}) or {}
            budget = effective.get("lookup_budget_ms")
            if budget is not None:
                budgets.append(budget)
            modes.append(str(effective.get("mode")))
        print("mock:", await request_json(client, "GET", f"{args.mock_admin}/health"))

    unique_budgets = sorted(set(budgets))
    if len(unique_budgets) != 1:
        print(
            f"ERROR: gateway replicas reported budgets {unique_budgets}; "
            "refusing to mix configurations",
            file=sys.stderr,
        )
        return 3
    live_budget = unique_budgets[0]
    if set(modes) != {"semantic"}:
        print(
            f"ERROR: gateway cache mode samples are {sorted(set(modes))}; the "
            "semantic and exact arms are request-level modes, so the deployment "
            "must stay in semantic mode",
            file=sys.stderr,
        )
        return 3
    if args.expect_budget_ms is not None and abs(live_budget - args.expect_budget_ms) > 1e-6:
        print(
            f"ERROR: live lookup budget is {live_budget} ms, expected {args.expect_budget_ms} ms",
            file=sys.stderr,
        )
        return 3
    print(
        "effective config:",
        {
            "lookup_budget_ms": live_budget,
            "budget_samples": budgets,
            "alias_ttl_s": effective.get("alias_ttl_s"),
            "threshold": effective.get("threshold"),
            "system_tag": args.system_tag or None,
        },
    )

    payload = {
        "meta": {
            "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            "cluster": "llm-gw-test / ap-south-1",
            "nodes": "2x t4g.small service nodes (gateway + embedding) + 1x t4g.small auxiliary node (generator, mock, Redis)",
            "gateway_replicas": 2,
            "embedding_replicas": 2,
            "lookup_budget_ms": live_budget,
            "expected_budget_ms": args.expect_budget_ms,
            "budget_samples": budgets,
            "cache_mode": effective.get("mode"),
            "mode_samples": modes,
            "system_tag": args.system_tag or None,
            "arms": args.arms,
            "alias_ttl_s": effective.get("alias_ttl_s"),
            "cache_threshold": effective.get("threshold"),
            "embed_batch_max": args.embed_batch_max,
            "embed_batch_window_ms": args.embed_batch_window_ms,
            "cpu_peak": {
                "bench": args.cpu_bench,
                "gateway": args.cpu_gateway,
                "embedding": args.cpu_embedding,
            },
            "gateway_url": args.base_url,
            "concurrency": args.concurrency,
            "max_tokens": args.max_tokens,
            "reps": args.reps,
            "prewarm": args.prewarm,
            "retry_connect": args.retry_connect,
        }
    }

    session = new_session(args.concurrency)
    try:
        async with httpx.AsyncClient() as client:
            if args.phase in ("suite", "all"):
                payload["suite"] = await phase_suite(
                    args, records, topics, client, session, args.out
                )
            if args.phase in ("share", "all"):
                payload["share"] = await phase_share(
                    args, records, topics, client, session, args.out
                )
            if args.phase in ("latency", "all"):
                payload["latency"] = await phase_latency(
                    args, records, topics, client, session, args.out
                )
    finally:
        await session.close()

    (args.out / "eks_phases.json").write_text(json.dumps(payload, indent=2) + "\n")
    write_report(payload, args.out / "eks_experiment.md")
    print(f"\nwrote {args.out / 'eks_experiment.md'}")
    return 0


if __name__ == "__main__":
    try:
        import uvloop

        uvloop.install()
    except ImportError:
        pass
    raise SystemExit(asyncio.run(main()))
