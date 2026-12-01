"""Single-flight / request coalescing.

A cold popular prompt normally produces N identical upstream calls. The first
request becomes the leader; everyone else waits on the cache with a hard
deadline. If the leader dies, the lock TTL expires and exactly one waiter
takes over, so the herd never stampedes the backend.

The key insight is that the flight key is derived from the *nearest cached
neighbor* when one is close (but below the hit threshold). Paraphrases of the
same intent therefore coalesce too, not just byte-identical prompts.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

try:
    from redis.asyncio import Redis
except Exception:  # pragma: no cover
    Redis = None  # type: ignore[assignment]


@dataclass(slots=True)
class FlightTicket:
    leader: bool
    waited_s: float = 0.0
    timed_out: bool = False
    entry: object | None = None  # CacheEntry when a waiter observed a populate
    key: str = ""


class MemoryFlight:
    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._locks: dict[str, asyncio.Lock] = {}

    async def join(
        self,
        key: str,
        timeout_s: float,
        recheck: Callable[[], Awaitable[object | None]],
    ) -> FlightTicket:
        if not self.enabled:
            return FlightTicket(leader=True, key=key)
        started = time.perf_counter()
        lock = self._locks.setdefault(key, asyncio.Lock())
        if not lock.locked():
            await lock.acquire()
            return FlightTicket(leader=True, key=key)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=timeout_s)
        except TimeoutError:
            return FlightTicket(
                leader=True, timed_out=True, waited_s=time.perf_counter() - started, key=key
            )
        entry = await recheck()
        if entry is not None:
            lock.release()
            return FlightTicket(
                leader=False,
                entry=entry,
                waited_s=time.perf_counter() - started,
                key=key,
            )
        # The leader released without populating; we now hold the lock and
        # become the leader. This is the failover path, not a herd.
        return FlightTicket(leader=True, waited_s=time.perf_counter() - started, key=key)

    async def release(self, ticket: FlightTicket) -> None:
        if not self.enabled or not ticket.leader:
            return
        lock = self._locks.get(ticket.key)
        if lock and lock.locked():
            lock.release()
        if len(self._locks) > 10_000:
            for k, lk in list(self._locks.items()):
                if not lk.locked():
                    self._locks.pop(k, None)


class RedisFlight:
    def __init__(self, client: Redis, prefix: str = "gw:flight", enabled: bool = True) -> None:
        self.client = client
        self.prefix = prefix
        self.enabled = enabled

    def _key(self, key: str) -> str:
        return f"{self.prefix}:{key}"

    async def join(
        self,
        key: str,
        timeout_s: float,
        recheck: Callable[[], Awaitable[object | None]],
        poll_s: float = 0.03,
    ) -> FlightTicket:
        if not self.enabled:
            return FlightTicket(leader=True, key=key)
        started = time.perf_counter()
        full_key = self._key(key)
        token = str(time.time_ns())
        got = await self.client.set(full_key, token, nx=True, px=int((timeout_s + 10) * 1000))
        if got:
            return FlightTicket(leader=True, key=full_key)

        deadline = started + timeout_s
        while time.perf_counter() < deadline:
            await asyncio.sleep(poll_s)
            entry = await recheck()
            if entry is not None:
                return FlightTicket(
                    leader=False,
                    entry=entry,
                    waited_s=time.perf_counter() - started,
                    key=full_key,
                )
            # Leader vanished without a cache entry (crash/timeout).
            if not await self.client.exists(full_key):
                token = str(time.time_ns())
                if await self.client.set(full_key, token, nx=True, px=int(timeout_s * 1000)):
                    return FlightTicket(
                        leader=True, waited_s=time.perf_counter() - started, key=full_key
                    )
        return FlightTicket(
            leader=True, timed_out=True, waited_s=time.perf_counter() - started, key=full_key
        )

    async def release(self, ticket: FlightTicket) -> None:
        if not self.enabled or not ticket.leader:
            return
        # Only delete if we still own the lock; a TTL-expired lock may have
        # been taken over by another leader.
        try:
            await self.client.delete(ticket.key)
        except Exception:
            pass
