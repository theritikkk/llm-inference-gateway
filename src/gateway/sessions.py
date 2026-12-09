"""Admin sessions and login throttling.

The cookie carries a random session id, never the admin token. Sessions are
stored in Redis when available so every replica accepts them; otherwise they
live in-process (single-replica dev). Login attempts are throttled per client
IP in-process, which is enough to make brute force impractical for a token
that should already be high entropy.
"""

from __future__ import annotations

import hmac
import secrets
import time
from collections import deque

try:
    from redis.asyncio import Redis
except Exception:  # pragma: no cover
    Redis = None  # type: ignore[assignment,misc]


class SessionStore:
    def __init__(self, redis_client: Redis | None, ttl_s: int = 8 * 3600) -> None:
        self.redis = redis_client
        self.ttl_s = ttl_s
        self._memory: dict[str, float] = {}

    @staticmethod
    def _key(sid: str) -> str:
        return f"gw:session:{sid}"

    async def create(self) -> str:
        sid = secrets.token_urlsafe(32)
        if self.redis is not None:
            try:
                await self.redis.setex(self._key(sid), self.ttl_s, "admin")
                return sid
            except Exception:
                # Redis outage must not turn admin login into a 500; this
                # session is then valid on this replica only.
                pass
        self._memory[sid] = time.time() + self.ttl_s
        return sid

    async def valid(self, sid: str) -> bool:
        if not sid or len(sid) > 200:
            return False
        if self.redis is not None:
            try:
                return bool(await self.redis.exists(self._key(sid)))
            except Exception:
                pass
        exp = self._memory.get(sid)
        if exp is None:
            return False
        if exp < time.time():
            self._memory.pop(sid, None)
            return False
        return True

    async def revoke(self, sid: str) -> None:
        if self.redis is not None:
            try:
                await self.redis.delete(self._key(sid))
            except Exception:
                pass
        self._memory.pop(sid, None)


class LoginThrottle:
    """Per-IP sliding window. In-process on purpose: it must work even when
    Redis is down, and it only needs to slow a human-driven brute force."""

    def __init__(self, limit: int = 5, window_s: float = 60.0) -> None:
        self.limit = limit
        self.window_s = window_s
        self._attempts: dict[str, deque[float]] = {}

    def _trim(self, q: deque[float], now: float) -> None:
        cutoff = now - self.window_s
        while q and q[0] < cutoff:
            q.popleft()

    def allowed(self, ip: str) -> bool:
        q = self._attempts.get(ip)
        if q is None:
            return True
        self._trim(q, time.time())
        if not q:
            # Drop idle IPs so the map cannot grow without bound.
            del self._attempts[ip]
            return True
        return len(q) < self.limit

    def record(self, ip: str) -> None:
        self._attempts.setdefault(ip, deque()).append(time.time())

    def retry_after(self, ip: str) -> int:
        q = self._attempts.get(ip)
        if not q:
            return 0
        self._trim(q, time.time())
        if len(q) < self.limit:
            return 0
        return max(1, int(self.window_s - (time.time() - q[0])))


def tokens_equal(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a, b)
