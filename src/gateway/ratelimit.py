"""Per-tenant token buckets.

Two dimensions (requests and tokens) are checked and consumed atomically.
Token cost is reserved from the prompt estimate at admission, then the actual
completion is settled afterwards. A Redis outage fails open by default: the
gateway's job is to serve traffic, not to become a new outage domain.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from dataclasses import dataclass

from .auth import TenantContext
from .config import Settings
from .metrics import GatewayMetrics

try:
    from redis.asyncio import Redis
    from redis.exceptions import RedisError
except Exception:  # pragma: no cover
    Redis = None  # type: ignore[assignment]

    class RedisError(Exception):  # type: ignore[no-redef]
        pass


LUA_CHECK = """
local now = redis.call('TIME')
local now_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
local ttl = tonumber(ARGV[7])

local function refill(key, cap, per_ms)
  local d = redis.call('HMGET', key, 'tokens', 'ts')
  local tokens = tonumber(d[1])
  local ts = tonumber(d[2])
  if tokens == nil then tokens = cap; ts = now_ms end
  tokens = math.min(cap, tokens + math.max(0, now_ms - ts) * per_ms)
  return tokens
end

local req_cap, req_per_ms, req_cost = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
local tok_cap, tok_per_ms, tok_cost = tonumber(ARGV[4]), tonumber(ARGV[5]), tonumber(ARGV[6])
local req_tokens = refill(KEYS[1], req_cap, req_per_ms)
local tok_tokens = refill(KEYS[2], tok_cap, tok_per_ms)
local req_ok = req_tokens >= req_cost
local tok_ok = tok_tokens >= tok_cost
local allowed = (req_ok and tok_ok) and 1 or 0

local req_retry, tok_retry = 0, 0
if not req_ok then req_retry = math.ceil((req_cost - req_tokens) / req_per_ms) end
if not tok_ok then tok_retry = math.ceil((tok_cost - tok_tokens) / tok_per_ms) end

if allowed == 1 then
  req_tokens = req_tokens - req_cost
  tok_tokens = tok_tokens - tok_cost
  redis.call('HSET', KEYS[1], 'tokens', req_tokens, 'ts', now_ms)
  redis.call('HSET', KEYS[2], 'tokens', tok_tokens, 'ts', now_ms)
  redis.call('PEXPIRE', KEYS[1], ttl)
  redis.call('PEXPIRE', KEYS[2], ttl)
else
  -- Persist only the refill so idle windows are not double-counted later.
  redis.call('HSET', KEYS[1], 'tokens', req_tokens, 'ts', now_ms)
  redis.call('HSET', KEYS[2], 'tokens', tok_tokens, 'ts', now_ms)
  redis.call('PEXPIRE', KEYS[1], ttl)
  redis.call('PEXPIRE', KEYS[2], ttl)
end

return {allowed, math.floor(req_tokens), req_retry, math.floor(tok_tokens), tok_retry}
"""

LUA_SETTLE = """
local now = redis.call('TIME')
local now_ms = tonumber(now[1]) * 1000 + math.floor(tonumber(now[2]) / 1000)
local cap = tonumber(ARGV[1])
local per_ms = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])
local d = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(d[1])
local ts = tonumber(d[2])
if tokens == nil then tokens = cap; ts = now_ms end
tokens = math.min(cap, tokens + math.max(0, now_ms - ts) * per_ms)
tokens = tokens - cost
if tokens < -cap then tokens = -cap end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now_ms)
redis.call('PEXPIRE', KEYS[1], ttl)
return tokens
"""


@dataclass(slots=True)
class Decision:
    allowed: bool
    dimension: str = ""
    retry_after_s: float = 0.0
    limit: int = 0
    remaining: int = 0

    def headers(self) -> dict[str, str]:
        h = {"x-ratelimit-limit-requests": str(self.limit)}
        if self.allowed:
            h["x-ratelimit-remaining-requests"] = str(self.remaining)
        else:
            h["retry-after"] = str(max(1, math.ceil(self.retry_after_s)))
        return h


class MemoryLimiter:
    def __init__(self, key_prefix: str = "") -> None:
        self._buckets: dict[str, list[float]] = {}
        self._lock = asyncio.Lock()

    async def check(
        self, tenant: TenantContext, prompt_tokens: int
    ) -> Decision:
        now = time.monotonic()
        async with self._lock:
            b = self._buckets.setdefault(
                tenant.tenant,
                [tenant.request_burst, now, tenant.token_burst, now],
            )
            req_cap, req_refill = tenant.request_burst, tenant.rpm / 60.0
            tok_cap, tok_refill = tenant.token_burst, tenant.tpm / 60.0
            b[0] = min(req_cap, b[0] + max(0.0, now - b[1]) * req_refill)
            b[1] = now
            b[2] = min(tok_cap, b[2] + max(0.0, now - b[3]) * tok_refill)
            b[3] = now
            req_ok = b[0] >= 1
            tok_ok = b[2] >= max(1, prompt_tokens)
            if req_ok and tok_ok:
                b[0] -= 1
                b[2] -= max(1, prompt_tokens)
                return Decision(True, limit=req_cap, remaining=int(b[0]))
            if not req_ok:
                retry = (1 - b[0]) / req_refill
                return Decision(False, "requests", retry, req_cap, int(b[0]))
            retry = (max(1, prompt_tokens) - b[2]) / tok_refill
            return Decision(False, "tokens", retry, req_cap, int(b[0]))

    async def settle(self, tenant: TenantContext, completion_tokens: int) -> None:
        if completion_tokens <= 0:
            return
        async with self._lock:
            b = self._buckets.get(tenant.tenant)
            if b is None:
                return
            b[2] -= completion_tokens


class RedisLimiter:
    def __init__(self, client: Redis, prefix: str) -> None:
        self.client = client
        self.prefix = prefix
        self._check = client.register_script(LUA_CHECK)
        self._settle = client.register_script(LUA_SETTLE)

    def _keys(self, tenant: str) -> tuple[str, str]:
        tag = "{" + tenant + "}"
        return (f"{self.prefix}:{tag}:req", f"{self.prefix}:{tag}:tok")

    async def check(self, tenant: TenantContext, prompt_tokens: int) -> Decision:
        req_key, tok_key = self._keys(tenant.tenant)
        cost = max(1, prompt_tokens)
        ttl = int(max(60, tenant.rpm / 60.0 * 2, tenant.tpm / 60.0 * 2) * 1000)
        raw = await self._check(
            keys=[req_key, tok_key],
            args=[
                tenant.request_burst,
                tenant.rpm / 60000.0,
                1,
                tenant.token_burst,
                tenant.tpm / 60000.0,
                cost,
                ttl,
            ],
        )
        allowed = int(raw[0]) == 1
        if allowed:
            return Decision(True, limit=tenant.request_burst, remaining=int(raw[1]))
        retry = max(int(raw[2]), int(raw[4]))
        dimension = "requests" if int(raw[2]) >= int(raw[4]) else "tokens"
        return Decision(False, dimension, retry / 1000.0, tenant.request_burst, int(raw[1]))

    async def settle(self, tenant: TenantContext, completion_tokens: int) -> None:
        if completion_tokens <= 0:
            return
        _, tok_key = self._keys(tenant.tenant)
        ttl = int(max(60, tenant.tpm / 60.0 * 2) * 1000)
        await self._settle(
            keys=[tok_key],
            args=[tenant.token_burst, tenant.tpm / 60000.0, completion_tokens, ttl],
        )


class HostedBudget:
    """In-process ceiling on paid-backend calls per tenant.

    Deliberately not Redis-backed: the distributed limiter fails open when
    Redis is unavailable, and that is exactly when an unbounded hosted bill
    could happen. This counter lives in the process, so it keeps working
    during a Redis outage. It is a coarse safety net, not a billing system.

    `reserve` is atomic: the check and the increment happen under one lock, so
    concurrent requests cannot all pass the check before any of them records.
    Callers must `refund` when the request ends up on a free backend or fails.
    """

    def __init__(self) -> None:
        self._calls: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    def _trim(self, q: deque[float], now: float) -> None:
        cutoff = now - 60.0
        while q and q[0] < cutoff:
            q.popleft()

    async def reserve(self, tenant: str, cap_per_min: int) -> bool:
        """Reserve one paid call. False means the cap is already reached."""
        if cap_per_min <= 0:
            return True
        now = time.monotonic()
        async with self._lock:
            q = self._calls.setdefault(tenant, deque())
            self._trim(q, now)
            if len(q) >= cap_per_min:
                return False
            q.append(now)
            return True

    async def refund(self, tenant: str) -> None:
        async with self._lock:
            q = self._calls.get(tenant)
            if q:
                q.pop()

    async def allow(self, tenant: str, cap_per_min: int) -> bool:
        """Non-reserving check. Prefer `reserve` on the request path."""
        if cap_per_min <= 0:
            return True
        now = time.monotonic()
        async with self._lock:
            q = self._calls.setdefault(tenant, deque())
            self._trim(q, now)
            return len(q) < cap_per_min

    async def record(self, tenant: str) -> None:
        async with self._lock:
            self._calls.setdefault(tenant, deque()).append(time.monotonic())

    async def used(self, tenant: str) -> int:
        now = time.monotonic()
        async with self._lock:
            q = self._calls.get(tenant)
            if not q:
                return 0
            self._trim(q, now)
            return len(q)


class RateLimiter:
    def __init__(
        self,
        settings: Settings,
        metrics: GatewayMetrics,
        redis_client: Redis | None,
    ) -> None:
        self.settings = settings
        self.metrics = metrics
        self.backend: MemoryLimiter | RedisLimiter
        if redis_client is not None:
            self.backend = RedisLimiter(redis_client, settings.ratelimit_key_prefix)
        else:
            self.backend = MemoryLimiter(settings.ratelimit_key_prefix)

    def attach_redis(self, redis_client: Redis) -> None:
        """Switch from the per-process fallback to the shared Redis limiter."""
        self.backend = RedisLimiter(redis_client, self.settings.ratelimit_key_prefix)

    async def check(self, tenant: TenantContext, prompt_tokens: int) -> Decision:
        if not self.settings.ratelimit_enabled:
            return Decision(True, limit=tenant.request_burst, remaining=tenant.request_burst)
        try:
            decision = await self.backend.check(tenant, prompt_tokens)
        except (RedisError, OSError):
            self.metrics.ratelimit_errors.inc()
            if self.settings.ratelimit_fail_open:
                return Decision(True, limit=tenant.request_burst, remaining=0)
            raise
        if not decision.allowed:
            self.metrics.ratelimit_rejections.labels(
                tenant=tenant.tenant, dimension=decision.dimension
            ).inc()
        return decision

    async def settle(self, tenant: TenantContext, completion_tokens: int) -> None:
        if not self.settings.ratelimit_enabled:
            return
        try:
            await self.backend.settle(tenant, completion_tokens)
        except (RedisError, OSError):
            self.metrics.ratelimit_errors.inc()
