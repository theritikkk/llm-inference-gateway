"""Benchmark the gateway against a real model instead of the mock upstreams.

The mock benchmarks control upstream latency exactly; this one answers the
"does it hold up with a real model?" question. It drives a running gateway
whose backend is a real model (Ollama by default; see scripts/real_bench.sh)
through three phases on the 160-prompt adversarial corpus:

  cache_off  every prompt with x-gateway-cache-bypass: 1 (control arm)
  cold       the same prompts, shuffled, into an empty cache namespace
  repeat     the same prompts again, cache warm from `cold`

Each phase uses its own system-prompt namespace, so no flush is needed and
`cache_off` never pollutes the cached phases.

Wrong-answer detection without a mock: a cache hit replays a stored response
byte for byte, so every hit's text is matched back to the miss that produced
it. A hit whose source belongs to a different topic group is a wrong hit.

Usage:
  python -m bench.real_model --base-url http://127.0.0.1:8081 --out bench/results/real_model
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import random
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx

CORPUS = Path(__file__).resolve().parent / "data" / "corpus.jsonl"


@dataclass
class Result:
    prompt_id: str
    group: str
    kind: str
    status: int = 0
    cache: str = ""
    reason: str = ""
    similarity: float | None = None
    upstream_calls: int = 0
    ttft_ms: float | None = None
    e2e_ms: float | None = None
    completion_tokens: int = 0
    finish_reason: str | None = None
    content: str = ""
    error: str | None = None
    source_group: str | None = None  # for hits: group of the miss that stored it
    group_seen: bool = False  # cold phase: an earlier prompt of this group was sent
    extra: dict = field(default_factory=dict)


def load_corpus(limit_groups: int | None) -> list[dict]:
    records = [json.loads(line) for line in CORPUS.read_text().splitlines() if line.strip()]
    if limit_groups:
        keep = sorted({r["group"] for r in records})[:limit_groups]
        records = [r for r in records if r["group"] in keep]
    return records


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))  # nearest-rank
    return ordered[min(rank, len(ordered)) - 1]


async def one(
    client: httpx.AsyncClient,
    args: argparse.Namespace,
    record: dict,
    namespace: str,
    *,
    bypass: bool,
) -> Result:
    res = Result(prompt_id=record["id"], group=record["group"], kind=record["kind"])
    headers = {"authorization": f"Bearer {args.api_key}", "accept": "text/event-stream"}
    if bypass:
        headers["x-gateway-cache-bypass"] = "1"
    body = {
        "model": args.model,
        "stream": True,
        "temperature": 0,
        "max_tokens": args.max_tokens,
        "stream_options": {"include_usage": True},
        "messages": [
            {"role": "system", "content": f"You are concise. benchmark namespace: {namespace}"},
            {"role": "user", "content": record["prompt"]},
        ],
    }
    started = time.perf_counter()
    parts: list[str] = []
    try:
        async with client.stream(
            "POST", f"{args.base_url}/v1/chat/completions", json=body, headers=headers
        ) as resp:
            res.status = resp.status_code
            res.cache = resp.headers.get("x-gateway-cache", "")
            res.reason = resp.headers.get("x-gateway-cache-reason", "")
            sim = resp.headers.get("x-gateway-cache-similarity")
            res.similarity = float(sim) if sim else None
            res.upstream_calls = int(resp.headers.get("x-gateway-upstream-calls", "0") or 0)
            if resp.status_code != 200:
                res.error = (await resp.aread()).decode(errors="replace")[:300]
                return res
            event = None
            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                obj = json.loads(data)
                if event == "error":
                    res.error = json.dumps(obj)[:300]
                    event = None
                    continue
                if obj.get("usage"):
                    res.completion_tokens = int(obj["usage"].get("completion_tokens") or 0)
                for choice in obj.get("choices") or []:
                    text = (choice.get("delta") or {}).get("content")
                    if text:
                        if res.ttft_ms is None:
                            res.ttft_ms = (time.perf_counter() - started) * 1000
                        parts.append(text)
                    if choice.get("finish_reason"):
                        res.finish_reason = choice["finish_reason"]
    except Exception as exc:  # noqa: BLE001 - recorded, not raised
        res.error = f"{type(exc).__name__}: {exc}"
    res.e2e_ms = (time.perf_counter() - started) * 1000
    res.content = "".join(parts)
    return res


async def run_phase(
    client: httpx.AsyncClient,
    args: argparse.Namespace,
    records: list[dict],
    namespace: str,
    *,
    bypass: bool,
) -> tuple[list[Result], float]:
    sem = asyncio.Semaphore(args.concurrency)
    done = 0

    async def guarded(rec: dict) -> Result:
        nonlocal done
        async with sem:
            r = await one(client, args, rec, namespace, bypass=bypass)
        done += 1
        if done % 20 == 0 or done == len(records):
            print(f"  {done}/{len(records)}", file=sys.stderr, flush=True)
        return r

    started = time.perf_counter()
    results = await asyncio.gather(*(guarded(r) for r in records))
    return list(results), time.perf_counter() - started


def attribute(results: list[Result], stored: dict[str, str]) -> None:
    """Map each hit back to the group whose miss stored that exact text."""
    for r in results:
        if r.cache == "miss" and r.content and r.finish_reason in ("stop", "length", None):
            stored.setdefault(r.content, r.group)
    for r in results:
        if r.cache == "hit":
            r.source_group = stored.get(r.content)


def summarize(results: list[Result], wall_s: float) -> dict:
    ok = [r for r in results if r.status == 200 and not r.error]
    hits = [r for r in ok if r.cache == "hit"]
    wrong = [r for r in hits if r.source_group and r.source_group != r.group]
    # Paraphrases sent after another prompt of the same group: the only
    # requests where a semantic (non-exact) hit is the right answer.
    recall_pool = [r for r in ok if r.group_seen and r.kind == "paraphrase"]

    def lat(rs: list[Result], key: str) -> dict:
        vals = [getattr(r, key) for r in rs if getattr(r, key) is not None]
        return {"p50": pct(vals, 50), "p95": pct(vals, 95), "n": len(vals)}

    return {
        "requests": len(results),
        "ok": len(ok),
        "errors": len(results) - len(ok),
        "wall_s": round(wall_s, 2),
        "hit_rate": round(len(hits) / len(ok), 4) if ok else None,
        "hits": len(hits),
        "hit_reasons": {k: sum(1 for r in hits if r.reason == k) for k in {r.reason for r in hits}},
        "wrong_group_hits": len(wrong),
        "unattributed_hits": sum(1 for r in hits if r.source_group is None),
        "seen_group_paraphrase_hits": sum(
            1 for r in recall_pool if r.cache == "hit" and r.source_group == r.group
        ),
        "seen_group_paraphrases": len(recall_pool),
        "upstream_calls": sum(r.upstream_calls for r in ok),
        "completion_tokens": sum(r.completion_tokens for r in ok),
        "ttft_ms": {
            "all": lat(ok, "ttft_ms"),
            "hit": lat(hits, "ttft_ms"),
            "miss": lat([r for r in ok if r.cache != "hit"], "ttft_ms"),
        },
        "e2e_ms": lat(ok, "e2e_ms"),
        "wrong_examples": [
            {
                "prompt_id": r.prompt_id,
                "group": r.group,
                "matched": r.source_group,
                "similarity": r.similarity,
            }
            for r in wrong[:10]
        ],
        "error_examples": [r.error for r in results if r.error][:5],
    }


def fmt(v: float | None) -> str:
    return "—" if v is None else f"{v:.0f}"


def write_report(path: Path, meta: dict, phases: dict[str, dict]) -> None:
    off = phases["cache_off"]
    lines = [
        "# Real-model benchmark",
        "",
        f"- When: {meta['timestamp']}",
        f"- Machine: {meta['machine']}",
        f"- Backend: {meta['backend']} (`{meta['upstream_model']}`)",
        f"- Gateway: threshold {meta['gateway']['threshold']}, embedder "
        f"`{meta['gateway']['embedder']}`, lookup budget {meta['gateway']['lookup_budget_ms']} ms",
        f"- Corpus: {meta['requests']} prompts, {meta['groups']} topic groups, "
        f"concurrency {meta['concurrency']}, max_tokens {meta['max_tokens']}, temperature 0",
        "",
        "| phase | hit rate | TTFT p50 | TTFT p95 | e2e p50 | e2e p95 | wall | upstream calls | wrong hits | errors |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, s in phases.items():
        hr = "—" if s["hit_rate"] is None else f"{s['hit_rate'] * 100:.1f}%"
        lines.append(
            f"| {name} | {hr} | {fmt(s['ttft_ms']['all']['p50'])} ms | "
            f"{fmt(s['ttft_ms']['all']['p95'])} ms | {fmt(s['e2e_ms']['p50'])} ms | "
            f"{fmt(s['e2e_ms']['p95'])} ms | {s['wall_s']:.1f} s | {s['upstream_calls']} | "
            f"{s['wrong_group_hits']} | {s['errors']} |"
        )
    cold, rep = phases["cold"], phases["repeat"]
    lines += [
        "",
        "## Reading it",
        "",
        f"- Repeat traffic vs cache off: wall {off['wall_s']:.1f} s → {rep['wall_s']:.1f} s "
        f"({off['wall_s'] / max(rep['wall_s'], 0.001):.1f}× faster), upstream calls "
        f"{off['upstream_calls']} → {rep['upstream_calls']}.",
        f"- Semantic recall (cold): {cold['seen_group_paraphrase_hits']}/"
        f"{cold['seen_group_paraphrases']} paraphrases were served the correct cached answer "
        "after an earlier prompt of the same group (no exact match is possible for these). "
        "With concurrency > 1 some of those earlier answers were still in flight.",
        f"- Wrong-group hits are matched by replayed text, not guessed: cold "
        f"{cold['wrong_group_hits']}, repeat {rep['wrong_group_hits']}"
        f" ({cold['unattributed_hits'] + rep['unattributed_hits']} hits could not be attributed).",
        "- Hit TTFT is gateway overhead only; miss TTFT includes real model prefill.",
        "",
    ]
    for name, s in phases.items():
        for ex in s["wrong_examples"]:
            lines.append(
                f"- {name}: `{ex['prompt_id']}` ({ex['group']}) served {ex['matched']}'s answer "
                f"at similarity {ex['similarity']}"
            )
    path.write_text("\n".join(lines) + "\n")


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base-url", default="http://127.0.0.1:8081")
    ap.add_argument("--api-key", default=os.environ.get("BENCH_API_KEY", "sk-dev-acme"))
    ap.add_argument(
        "--admin-token", default=os.environ.get("GATEWAY_ADMIN_TOKEN", "dev-admin-token")
    )
    ap.add_argument("--model", default="local", help="gateway model alias")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--max-tokens", type=int, default=64)
    ap.add_argument("--limit-groups", type=int, default=None, help="use only the first N groups")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--timeout-s", type=float, default=300.0)
    ap.add_argument("--out", type=Path, default=Path("bench/results/real_model"))
    args = ap.parse_args()

    records = load_corpus(args.limit_groups)
    rng = random.Random(args.seed)
    order = records[:]
    rng.shuffle(order)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    limits = httpx.Limits(max_connections=args.concurrency + 4)
    async with httpx.AsyncClient(timeout=args.timeout_s, limits=limits) as client:
        try:
            cfg = (
                await client.get(
                    f"{args.base_url}/admin/config", headers={"x-admin-token": args.admin_token}
                )
            ).json()
        except Exception as exc:  # noqa: BLE001
            print(f"gateway not reachable at {args.base_url}: {exc}", file=sys.stderr)
            return 2
        backends = [b for b in cfg.get("backends", []) if b.get("enabled", True)]
        backend = backends[0] if backends else {}
        upstream = (backend.get("models") or {}).get(args.model) or (
            backend.get("models") or {}
        ).get("*")

        # Warm the model so the first measured request does not pay model load.
        print("warming model…", file=sys.stderr)
        await one(
            client,
            args,
            {"id": "warmup", "group": "-", "kind": "-", "prompt": "Say OK."},
            f"warmup-{run_id}",
            bypass=True,
        )

        phases: dict[str, dict] = {}
        raw: dict[str, list[dict]] = {}
        stored: dict[str, str] = {}
        cache_ns = f"real-{run_id}"

        print("phase cache_off", file=sys.stderr)
        res, wall = await run_phase(client, args, order, f"off-{run_id}", bypass=True)
        phases["cache_off"] = summarize(res, wall)
        raw["cache_off"] = [asdict(r) for r in res]

        print("phase cold", file=sys.stderr)
        rng.shuffle(order)
        seen: set[str] = set()
        for rec in order:
            rec["_seen"] = rec["group"] in seen
            seen.add(rec["group"])
        res, wall = await run_phase(client, args, order, cache_ns, bypass=False)
        for r, rec in zip(res, order, strict=True):
            r.group_seen = rec["_seen"]
        attribute(res, stored)
        phases["cold"] = summarize(res, wall)
        raw["cold"] = [asdict(r) for r in res]

        print("phase repeat", file=sys.stderr)
        rng.shuffle(order)
        res, wall = await run_phase(client, args, order, cache_ns, bypass=False)
        attribute(res, stored)
        phases["repeat"] = summarize(res, wall)
        raw["repeat"] = [asdict(r) for r in res]

    meta = {
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": f"{platform.system()} {platform.machine()} / Python {platform.python_version()}",
        "backend": backend.get("name"),
        "upstream_model": upstream,
        "gateway": {
            "threshold": cfg["cache"]["threshold"],
            "embedder": cfg.get("embedder"),
            "lookup_budget_ms": cfg["cache"].get("lookup_budget_ms"),
        },
        "requests": len(records),
        "groups": len({r["group"] for r in records}),
        "concurrency": args.concurrency,
        "max_tokens": args.max_tokens,
        "seed": args.seed,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "real_model.json").write_text(
        json.dumps({"meta": meta, "phases": phases}, indent=2)
    )
    with (args.out / "real_model_requests.jsonl").open("w") as fh:
        for phase, rows in raw.items():
            for row in rows:
                fh.write(json.dumps({"phase": phase, **row}) + "\n")
    write_report(args.out / "real_model.md", meta, phases)
    print((args.out / "real_model.md").read_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
