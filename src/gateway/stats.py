"""In-process operational stats: cheap counters + a bounded latency reservoir.

Prometheus is the source of truth for dashboards/alerts. This exists so the
benchmark harness and the live dashboard can read exact counters and
percentiles without parsing exposition text or running a Prometheus server.
"""

from __future__ import annotations

import math
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from threading import Lock


def percentile(samples: list[float], p: float) -> float:
    """Nearest-rank percentile. Callers must pass a non-empty list."""
    if not samples:
        raise ValueError("percentile of an empty sample")
    ordered = sorted(samples)
    # Nearest-rank: robust for small n and matches what we report.
    rank = max(1, math.ceil(p / 100.0 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


@dataclass
class RequestRecord:
    request_id: str
    tenant: str
    model: str
    cache: str
    backend: str | None
    ttft_ms: float | None
    total_ms: float
    prompt_tokens: int
    completion_tokens: int
    status: int
    error: str | None = None
    similarity: float | None = None
    ts: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {
            "request_id": self.request_id,
            "tenant": self.tenant,
            "model": self.model,
            "cache": self.cache,
            "backend": self.backend,
            "ttft_ms": round(self.ttft_ms, 2) if self.ttft_ms is not None else None,
            "total_ms": round(self.total_ms, 2),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "status": self.status,
            "error": self.error,
            "similarity": round(self.similarity, 4) if self.similarity is not None else None,
            "ts": round(self.ts, 3),
        }


class Stats:
    def __init__(self, recent_limit: int = 500) -> None:
        self._lock = Lock()
        self.started_at = time.time()
        self.counters: Counter[str] = Counter()
        self.ttft_cache: dict[str, list[float]] = {"hit": [], "miss": [], "bypass": []}
        self.ttft_all: list[float] = []
        self.recent: deque[RequestRecord] = deque(maxlen=recent_limit)
        self.backend_counters: Counter[str] = Counter()
        self.flight: Counter[str] = Counter()
        self.cost_usd = 0.0

    def incr(self, name: str, value: int = 1) -> None:
        with self._lock:
            self.counters[name] += value

    def record_ttft(self, cache: str, seconds: float) -> None:
        with self._lock:
            self.ttft_cache.setdefault(cache, []).append(seconds)
            self.ttft_all.append(seconds)

    def record_request(self, record: RequestRecord) -> None:
        with self._lock:
            self.counters["requests"] += 1
            if record.status >= 400:
                self.counters["errors"] += 1
            if record.cache == "hit":
                self.counters["cache_hits"] += 1
            elif record.cache == "miss":
                self.counters["cache_misses"] += 1
            elif record.cache == "bypass":
                self.counters["cache_bypass"] += 1
            if record.backend:
                self.backend_counters[record.backend] += 1
            self.counters["prompt_tokens"] += record.prompt_tokens
            self.counters["completion_tokens"] += record.completion_tokens
            self.recent.append(record)

    def add_cost(self, usd: float) -> None:
        if usd:
            with self._lock:
                self.cost_usd += usd

    def reset(self) -> None:
        with self._lock:
            self.counters.clear()
            self.backend_counters.clear()
            self.flight.clear()
            self.ttft_cache = {"hit": [], "miss": [], "bypass": []}
            self.ttft_all = []
            self.recent.clear()
            self.cost_usd = 0.0
            self.started_at = time.time()

    def snapshot(self) -> dict:
        with self._lock:
            c = dict(self.counters)
            ttfts = {k: list(v) for k, v in self.ttft_cache.items()}
            all_ttft = list(self.ttft_all)
            recent = [r.as_dict() for r in list(self.recent)[-50:]][::-1]
            backends = dict(self.backend_counters)
            flight = dict(self.flight)
            started = self.started_at
            cost = self.cost_usd

        lookups = c.get("cache_hits", 0) + c.get("cache_misses", 0) + c.get("cache_errors", 0)
        hits = c.get("cache_hits", 0)
        ttft_out = {}
        for key, samples in ttfts.items():
            if samples:
                ttft_out[key] = {
                    "p50": round(percentile(samples, 50) * 1000, 1),
                    "p95": round(percentile(samples, 95) * 1000, 1),
                    "p99": round(percentile(samples, 99) * 1000, 1),
                    "n": len(samples),
                }
        uptime = max(0.001, time.time() - started)
        completion = c.get("completion_tokens", 0)
        return {
            "uptime_s": round(time.time() - started, 1),
            "counters": c,
            "backends": backends,
            "cost_usd": round(cost, 6),
            "tokens_per_sec": round(completion / uptime, 1) if completion else None,
            "cache": {
                "hits": hits,
                "misses": c.get("cache_misses", 0),
                "errors": c.get("cache_errors", 0),
                "bypass": c.get("cache_bypass", 0),
                "stores": c.get("cache_stores", 0),
                "lookups": lookups,
                "hit_rate": round(hits / lookups, 4) if lookups else None,
            },
            "ttft_ms": ttft_out,
            "ttft_all_ms": {
                "p50": round(percentile(all_ttft, 50) * 1000, 1) if all_ttft else None,
                "p95": round(percentile(all_ttft, 95) * 1000, 1) if all_ttft else None,
                "n": len(all_ttft),
            },
            "singleflight": flight,
            "recent": recent,
        }
