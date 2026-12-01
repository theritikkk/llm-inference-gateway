"""Async SSE load client used by the benchmark.

Measures TTFT at the client, not at the gateway: the clock starts before the
POST and stops on the first chunk that carries `delta.content`. That is the
number a user feels, and it includes gateway lookup, embedding, queueing, and
upstream time.

Why aiohttp instead of httpx: at 50 concurrent SSE streams, a single Python
event loop is part of the measurement. httpx's per-stream bookkeeping added
150-300 ms of apparent TTFT on this machine; aiohttp + uvloop brings the same
workload down to roughly the 20-50 ms range, which is close to the 50-process
`curl` control. The benchmark still reports client-side numbers and never
subtracts harness cost, but it should not invent it either.

The benchmark mock returns text that starts with `On <first 8 words>:`, so the
client can also detect a cache hit that served a *different topic* without
trusting the gateway's own labels. That is how the end-to-end collision count
in the report is produced.
"""

from __future__ import annotations

import asyncio
import json
import math
import random
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any

import aiohttp

from bench.analysis import (
    CLASSES,
    FIRST_SIGHT_PARAPHRASE,
    REPEAT_PARAPHRASE,
    classify_prompts,
    prewarm_key_set,
)


@dataclass
class RequestResult:
    request_id: str
    prompt_id: str
    group: str
    topic: str
    kind: str
    prompt: str
    status: int = 0
    cache: str | None = None
    backend: str | None = None
    ttft_ms: float | None = None
    total_ms: float = 0.0
    start_offset_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    upstream_calls: int = 0
    similarity: float | None = None
    finish_reason: str | None = None
    error: str | None = None
    content: str = ""
    response_group: str | None = None
    response_topic: str | None = None
    retries: int = 0
    cache_reason: str | None = None
    cache_mode: str | None = None
    # One of prewarmed_exact | first_sight_paraphrase | repeat_paraphrase.
    # Assigned by the shared classifier after the batch, from request start
    # order and normalized prompt text.
    request_class: str | None = None
    # Backward-compatible projection of request_class for older readers.
    first_sight: bool | None = None

    @property
    def ok(self) -> bool:
        return self.status == 200 and self.error is None

    @property
    def wrong_group(self) -> bool:
        return self.cache == "hit" and self.response_group is not None and self.response_group != self.group

    @property
    def stream_tokens_per_sec(self) -> float | None:
        if self.completion_tokens <= 0 or self.ttft_ms is None:
            return None
        stream_s = (self.total_ms - self.ttft_ms) / 1000
        if stream_s <= 0.001:
            return None
        return self.completion_tokens / stream_s


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def topic_of(prompt: str) -> str:
    """Mirror mock_upstream.response_text so responses can be attributed."""
    return " ".join(prompt.split()[:8]).strip(" .,:;?!")


def build_topic_map(records: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for record in records:
        topic = topic_of(record["prompt"])
        existing = out.get(topic)
        if existing is not None and existing != record["group"]:
            # Do not silently attribute an ambiguous prefix.
            out[topic] = "?"
        else:
            out[topic] = record["group"]
    return out


def attribute_response(content: str, topics: dict[str, str]) -> tuple[str | None, str | None]:
    if not content.startswith("On "):
        return None, None
    body = content[3:]
    # Longest prefix wins, so one topic cannot shadow another.
    matches = sorted(
        ((topic, group) for topic, group in topics.items() if body.startswith(topic + ":")),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    if not matches:
        return None, None
    topic, group = matches[0]
    return topic, group


async def one_request(
    session: aiohttp.ClientSession,
    base_url: str,
    api_key: str,
    record: dict,
    *,
    model: str = "local",
    max_tokens: int = 48,
    bypass_cache: bool = False,
    timeout_s: float = 120.0,
    topics: dict[str, str] | None = None,
    run_started: float | None = None,
    system_tag: str | None = None,
    cache_mode: str | None = None,
) -> RequestResult:
    result = RequestResult(
        request_id="",
        prompt_id=record["id"],
        group=record["group"],
        topic=record["topic"],
        kind=record["kind"],
        prompt=record["prompt"],
        cache_mode=cache_mode,
    )
    headers = {
        "authorization": f"Bearer {api_key}",
        "x-request-id": f"bench-{record['id']}-{time.time_ns()}",
        "accept": "text/event-stream",
    }
    if bypass_cache:
        headers["x-gateway-cache-bypass"] = "1"
    if cache_mode:
        headers["x-gateway-cache-mode"] = cache_mode
    messages = []
    if system_tag:
        # A distinct system prompt gives this run its own cache namespace
        # (the namespace includes a fingerprint of system/developer text).
        # It isolates benchmark points without flushing a shared cache.
        messages.append({"role": "system", "content": f"benchmark namespace: {system_tag}"})
    messages.append({"role": "user", "content": record["prompt"]})
    body = {
        "model": model,
        "messages": messages,
        "stream": True,
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "stream_options": {"include_usage": True},
    }
    started = time.perf_counter()
    if run_started is not None:
        result.start_offset_ms = (started - run_started) * 1000
    parts: list[str] = []
    usage: dict[str, Any] = {}
    meta: dict[str, Any] = {}
    error_event: str | None = None
    event_name: str | None = None
    try:
        async with session.post(
            f"{base_url}/v1/chat/completions",
            json=body,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout_s, sock_read=timeout_s),
        ) as response:
            result.status = response.status
            result.cache = response.headers.get("x-gateway-cache")
            result.cache_reason = response.headers.get("x-gateway-cache-reason")
            result.cache_mode = (
                response.headers.get("x-gateway-cache-mode") or result.cache_mode
            )
            result.backend = response.headers.get("x-gateway-backend")
            if response.status != 200:
                raw = await response.read()
                result.error = raw.decode(errors="replace")[:800]
            else:
                async for raw_line in response.content:
                    line = raw_line.decode(errors="replace").strip()
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data:
                        continue
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if event_name == "error" or obj.get("error"):
                        error_event = json.dumps(obj.get("error") or obj)
                        event_name = None
                        continue
                    event_name = None
                    if obj.get("usage"):
                        usage = obj["usage"]
                    if obj.get("gateway"):
                        meta = obj["gateway"]
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    delta = choice.get("delta") or {}
                    content = delta.get("content")
                    if choice.get("finish_reason"):
                        result.finish_reason = choice["finish_reason"]
                    if content:
                        if result.ttft_ms is None:
                            result.ttft_ms = (time.perf_counter() - started) * 1000
                        if len(parts) < 400:
                            parts.append(content)
    except Exception as exc:  # noqa: BLE001 - benchmark records failures, never hides them
        result.status = 0
        result.error = f"{type(exc).__name__}: {exc}"
    result.total_ms = (time.perf_counter() - started) * 1000
    result.content = "".join(parts)
    if result.ttft_ms is None and result.ok and result.content:
        result.ttft_ms = result.total_ms
    result.prompt_tokens = int(usage.get("prompt_tokens") or 0)
    result.completion_tokens = int(usage.get("completion_tokens") or 0)
    if meta:
        result.request_id = meta.get("request_id") or result.request_id
        result.cache = meta.get("cache") or result.cache
        result.backend = meta.get("backend") or result.backend
        result.upstream_calls = int(meta.get("upstream_calls") or 0)
        result.similarity = meta.get("cache_similarity")
        if meta.get("stream_truncated"):
            result.error = result.error or "stream_truncated"
    if error_event:
        result.error = error_event[:800]
    if topics is not None and result.content:
        result.response_topic, result.response_group = attribute_response(result.content, topics)
    return result


def new_session(concurrency: int) -> aiohttp.ClientSession:
    """A session whose pool can hold the whole concurrent working set."""
    limit = max(20, concurrency * 2)
    connector = aiohttp.TCPConnector(
        limit=limit,
        limit_per_host=limit,
        keepalive_timeout=60.0,
        enable_cleanup_closed=False,
    )
    timeout = aiohttp.ClientTimeout(total=180.0, connect=10.0, sock_read=180.0)
    return aiohttp.ClientSession(connector=connector, timeout=timeout)


def apply_classification(
    results: list[RequestResult], preexisting: set[str] | None = None
) -> None:
    """Assign the three-class label using the one shared classifier."""
    prewarm = prewarm_key_set(preexisting or ())
    classes = classify_prompts(
        [(r.prompt, r.start_offset_ms) for r in results], prewarm
    )
    for result, label in zip(results, classes, strict=True):
        result.request_class = label
        result.first_sight = label == FIRST_SIGHT_PARAPHRASE


async def run_batch(
    records: list[dict],
    *,
    base_url: str,
    api_key: str,
    concurrency: int = 50,
    model: str = "local",
    max_tokens: int = 48,
    bypass_cache: bool = False,
    seed: int = 7,
    topics: dict[str, str] | None = None,
    session: aiohttp.ClientSession | None = None,
    retry_connect: int = 0,
    preexisting: set[str] | None = None,
    system_tag: str | None = None,
    cache_mode: str | None = None,
) -> tuple[list[RequestResult], float]:
    """Send every record with a fixed concurrency cap. Returns (results, wall_s).

    Pass an existing `session` to keep TCP connections warm across a prewarm
    phase. A fresh session's connection setup would otherwise be counted in
    TTFT and would make the gateway look slower than it is.

    `retry_connect` retries requests that never reached the server
    (`status == 0`). That is client-side hygiene: a failed TCP connect is not
    a gateway measurement. It never retries a request the server saw.

    `preexisting` is the set of prompt texts the cache was seeded with before
    measurement. A text in that set is never tagged first-sight, even on its
    first measured request. Within the measured batch, only the first request
    for each distinct prompt text is first-sight.
    """
    shuffled = [dict(record) for record in records]
    random.Random(seed).shuffle(shuffled)
    semaphore = asyncio.Semaphore(concurrency)
    run_started = time.perf_counter()
    owns_session = session is None
    if session is None:
        session = new_session(concurrency)

    try:
        async def worker(record: dict) -> RequestResult:
            async with semaphore:
                result = await one_request(
                    session,
                    base_url,
                    api_key,
                    record,
                    model=model,
                    max_tokens=max_tokens,
                    bypass_cache=bypass_cache,
                    topics=topics,
                    run_started=run_started,
                    system_tag=system_tag,
                    cache_mode=cache_mode,
                )
                attempts = 0
                while result.status == 0 and attempts < retry_connect:
                    attempts += 1
                    await asyncio.sleep(0.05 * attempts)
                    result = await one_request(
                        session,
                        base_url,
                        api_key,
                        record,
                        model=model,
                        max_tokens=max_tokens,
                        bypass_cache=bypass_cache,
                        topics=topics,
                        run_started=run_started,
                        system_tag=system_tag,
                        cache_mode=cache_mode,
                    )
                result.retries = attempts
                return result

        results = await asyncio.gather(*(worker(record) for record in shuffled))
    finally:
        if owns_session:
            await session.close()

    wall_s = time.perf_counter() - run_started
    final = list(results)
    apply_classification(final, preexisting)
    return final, wall_s


def summarize(
    results: list[RequestResult],
    wall_s: float,
    *,
    name: str,
    preexisting: set[str] | None = None,
) -> dict:
    if any(r.request_class is None for r in results):
        apply_classification(results, preexisting)
    ok = [r for r in results if r.ok]
    ttfts = [r.ttft_ms for r in ok if r.ttft_ms is not None]
    hits = [r for r in ok if r.cache == "hit"]
    misses = [r for r in ok if r.cache == "miss"]
    upstream = [r for r in ok if r.cache in ("miss", "bypass")]
    exact_hits = [r for r in hits if (r.similarity or 0.0) >= 0.9999]
    semantic_hits = [r for r in hits if (r.similarity or 0.0) < 0.9999]
    paraphrases = [r for r in results if r.kind == "paraphrase"]
    status_counts: dict[str, int] = {}
    cache_counts: dict[str, int] = {}
    for r in results:
        status_counts[str(r.status)] = status_counts.get(str(r.status), 0) + 1
        label = r.cache or "unknown"
        cache_counts[label] = cache_counts.get(label, 0) + 1
    wrong = [r for r in results if r.wrong_group]
    correct_hits = [
        r for r in hits if r.response_group is not None and r.response_group == r.group
    ]
    # A hit is "unattributed" when the client could not map the response back
    # to a topic (e.g. a non-mock upstream). Those are neither correct nor
    # wrong; precision is reported over attributed hits only.
    unattributed = [
        r for r in hits if r.response_group is None
    ]
    attributed_hits = len(hits) - len(unattributed)
    stream_rates = [r.stream_tokens_per_sec for r in misses if r.stream_tokens_per_sec]
    retries = sum(r.retries for r in results)

    def ttft_block(subset: list[RequestResult]) -> dict:
        vals = [r.ttft_ms for r in subset if r.ttft_ms is not None]
        return {
            "n": len(vals),
            "p50": percentile(vals, 50),
            "p95": percentile(vals, 95),
            "p99": percentile(vals, 99),
            "mean": sum(vals) / len(vals) if vals else None,
        }

    def distinct_wrong_pairs(subset: list[RequestResult]) -> int:
        return len(
            {
                (r.group, r.response_group)
                for r in subset
                if r.wrong_group and r.response_group is not None
            }
        )

    def hit_block(subset: list[RequestResult]) -> dict:
        """Hit rate plus precision over attributed hits for one subset."""
        sub_ok = [r for r in subset if r.ok]
        sub_hits = [r for r in sub_ok if r.cache == "hit"]
        sub_attributed = [r for r in sub_hits if r.response_group is not None]
        sub_correct = [r for r in sub_attributed if r.response_group == r.group]
        return {
            "requests": len(subset),
            "ok": len(sub_ok),
            "hits": len(sub_hits),
            "hit_rate": round(len(sub_hits) / len(sub_ok), 4) if sub_ok else None,
            "correct_hits": len(sub_correct),
            "wrong_hits": len(sub_attributed) - len(sub_correct),
            "unattributed_hits": len(sub_hits) - len(sub_attributed),
            "distinct_wrong_pairs": distinct_wrong_pairs(subset),
            "precision": round(len(sub_correct) / len(sub_attributed), 4)
            if sub_attributed
            else None,
        }

    def semantic_hit(result: RequestResult) -> bool:
        if result.cache != "hit":
            return False
        if result.cache_reason == "semantic":
            return True
        # Old artifacts did not record a hit reason. A non-exact similarity is
        # the only honest fallback; exact/alias hits are not semantic lookups.
        return result.cache_reason is None and (result.similarity or 0.0) < 0.9999

    def lookup_block(subset: list[RequestResult]) -> dict:
        """Hits, attempted recall, and explicit skip reasons for one subset."""
        eligible = [r for r in subset if r.cache in ("hit", "miss")]
        hits = [r for r in eligible if r.cache == "hit"]
        reasons = Counter(r.cache_reason or "unrecorded" for r in subset)
        budget = [r for r in eligible if r.cache_reason == "lookup_budget"]
        mode_skips = [r for r in eligible if r.cache_reason == "semantic_disabled"]
        attempted = [
            r
            for r in eligible
            if r.cache_reason not in ("lookup_budget", "semantic_disabled")
        ]
        attempted_hits = [r for r in attempted if r.cache == "hit"]
        attempted_misses = [r for r in attempted if r.cache == "miss"]
        sem_hits = [r for r in hits if semantic_hit(r)]
        sem_attempts = sem_hits + attempted_misses
        return {
            "eligible": len(eligible),
            "hits": len(hits),
            "hit_rate": round(len(hits) / len(eligible), 4) if eligible else None,
            "exact_alias_hits": len(hits) - len(sem_hits),
            "semantic_hits": len(sem_hits),
            "attempted_lookups": len(attempted),
            "attempted_hits": len(attempted_hits),
            "attempted_misses": len(attempted_misses),
            "attempted_recall": round(len(attempted_hits) / len(attempted), 4)
            if attempted
            else None,
            "semantic_attempts": len(sem_attempts),
            "semantic_recall": round(len(sem_hits) / len(sem_attempts), 4)
            if sem_attempts
            else None,
            "budget_skips": len(budget),
            "semantic_disabled_skips": len(mode_skips),
            "reasons": dict(reasons),
        }

    para_first = [r for r in paraphrases if r.request_class == FIRST_SIGHT_PARAPHRASE]
    para_repeat = [r for r in paraphrases if r.request_class == REPEAT_PARAPHRASE]
    by_class = {
        label: [r for r in results if r.request_class == label] for label in CLASSES
    }
    total_tokens = sum(r.completion_tokens for r in ok)
    prompt_tokens = sum(r.prompt_tokens for r in ok)
    return {
        "name": name,
        "wall_s": round(wall_s, 3),
        "requests": len(results),
        "ok": len(ok),
        "errors": len(results) - len(ok),
        "requests_per_sec": round(len(results) / wall_s, 2) if wall_s > 0 else None,
        "status_counts": status_counts,
        "cache_counts": cache_counts,
        "hit_rate": round(len(hits) / len(ok), 4) if ok else None,
        "correct_hits": len(correct_hits),
        "wrong_hits": len(wrong),
        "unattributed_hits": len(unattributed),
        "hit_precision": round(len(correct_hits) / attributed_hits, 4)
        if attributed_hits
        else None,
        "connect_retries": retries,
        "prewarm_keys": sorted(prewarm_key_set(preexisting or ())),
        "class_counts": {label: len(by_class[label]) for label in CLASSES},
        "classes": {
            label: {
                **hit_block(by_class[label]),
                **lookup_block(by_class[label]),
            }
            for label in CLASSES
        },
        "cache_reason_counts": dict(
            Counter(r.cache_reason or "unrecorded" for r in results)
        ),
        "distinct_wrong_pairs": distinct_wrong_pairs(results),
        "paraphrase": {
            **hit_block(paraphrases),
            **lookup_block(paraphrases),
            "first_sight": {
                **hit_block(para_first),
                **lookup_block(para_first),
            },
            "repeat": {
                **hit_block(para_repeat),
                **lookup_block(para_repeat),
            },
        },
        "first_sight": hit_block(para_first),
        "repeat": hit_block(para_repeat),
        "ttft_ms": {
            "all": ttft_block(ok),
            "hit": ttft_block(hits),
            "exact": ttft_block(exact_hits),
            "semantic": ttft_block(semantic_hits),
            "miss": ttft_block(misses),
            "upstream": ttft_block(upstream),
        },
        "total_ms": {
            "p50": percentile([r.total_ms for r in ok], 50),
            "p95": percentile([r.total_ms for r in ok], 95),
            "p99": percentile([r.total_ms for r in ok], 99),
        },
        "stream_tokens_per_sec": {
            "p50": percentile(stream_rates, 50),
            "p95": percentile(stream_rates, 95),
            "n": len(stream_rates),
        },
        "tokens": {"prompt": prompt_tokens, "completion": total_tokens},
        "upstream_calls_client": sum(r.upstream_calls for r in results),
        "wrong_group_hits": len(wrong),
        "wrong_group_examples": [
            {
                "prompt_id": r.prompt_id,
                "query_group": r.group,
                "response_group": r.response_group,
                "similarity": r.similarity,
                "prompt": r.prompt,
            }
            for r in wrong[:10]
        ],
        "errors_detail": [
            {"prompt_id": r.prompt_id, "status": r.status, "error": r.error}
            for r in results
            if not r.ok
        ][:10],
    }


def as_dict(result: RequestResult) -> dict:
    return {
        "request_id": result.request_id,
        "prompt_id": result.prompt_id,
        "group": result.group,
        "topic": result.topic,
        "kind": result.kind,
        "prompt": result.prompt,
        "status": result.status,
        "cache": result.cache,
        "backend": result.backend,
        "ttft_ms": round(result.ttft_ms, 3) if result.ttft_ms is not None else None,
        "total_ms": round(result.total_ms, 3),
        "start_offset_ms": round(result.start_offset_ms, 3),
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "upstream_calls": result.upstream_calls,
        "similarity": result.similarity,
        "finish_reason": result.finish_reason,
        "error": result.error,
        "content": result.content[:1000],
        "response_topic": result.response_topic,
        "response_group": result.response_group,
        "wrong_group": result.wrong_group,
        "cache_reason": result.cache_reason,
        "cache_mode": result.cache_mode,
        "request_class": result.request_class,
        "first_sight": result.first_sight,
    }
