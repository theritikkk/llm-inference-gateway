from __future__ import annotations

import time
from dataclasses import dataclass
from typing import cast

import numpy as np

try:  # optional at import time; Redis is required only for the Redis backend
    from redis.asyncio import Redis
    from redis.exceptions import RedisError
except Exception:  # pragma: no cover
    Redis = None  # type: ignore[assignment,misc]

    class RedisError(Exception):  # type: ignore[no-redef]
        pass


from .. import jsonutil
from ..errors import GatewayError


@dataclass(frozen=True, slots=True)
class CacheGeneration:
    """A write's cache epoch.

    A flush increments one of these counters. A write is allowed only if both
    counters still match the values captured when the write was queued. That
    closes the race where a background writer lands after a flush.
    """

    global_gen: int
    namespace_gen: int

    def as_dict(self) -> dict[str, int]:
        return {"global": self.global_gen, "namespace": self.namespace_gen}


@dataclass(slots=True)
class AliasPointer:
    """Query-id → source-entry-id. Never a second copy of the answer."""

    source_id: str
    similarity: float


@dataclass(slots=True)
class CacheEntry:
    id: str
    text: str
    response: str
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    backend: str
    model: str
    created_at: float
    expires_at: float
    hits: int = 0

    def to_json(self) -> bytes:
        return jsonutil.dumps(
            {
                "id": self.id,
                "text": self.text,
                "response": self.response,
                "finish_reason": self.finish_reason,
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "backend": self.backend,
                "model": self.model,
                "created_at": self.created_at,
                "expires_at": self.expires_at,
                "hits": self.hits,
            }
        )

    @classmethod
    def from_json(cls, blob: bytes) -> CacheEntry:
        d = jsonutil.loads(blob)
        return cls(**d)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))


class MemoryStore:
    """In-process store for tests and single-node deployments."""

    def __init__(self, max_entries: int = 2000, ttl_s: int = 3600) -> None:
        self.max_entries = max_entries
        self.ttl_s = ttl_s
        self._data: dict[str, dict[str, tuple[CacheEntry, np.ndarray | None]]] = {}
        self._order: dict[str, list[str]] = {}
        self._aliases: dict[str, dict[str, object]] = {}
        self._global_gen = 0
        self._ns_gen: dict[str, int] = {}
        self._writers: dict[str, int] = {}

    async def writer_add(self, writer_id: str, delta: int, ttl_s: int = 120) -> bool:
        """Track one background-write job for a gateway process.

        The count is what a flush waits on when it drains writers across every
        replica. A process that dies without decrementing leaves a key that the
        Redis backend expires; here the store dies with the process.
        """
        value = self._writers.get(writer_id, 0) + delta
        if value <= 0:
            self._writers.pop(writer_id, None)
        else:
            self._writers[writer_id] = value
        return True

    async def writers(self) -> dict[str, int]:
        """Pending background-write jobs per gateway process."""
        return dict(self._writers)

    async def generation(self, ns: str) -> CacheGeneration:
        return CacheGeneration(self._global_gen, self._ns_gen.get(ns, 0))

    async def global_generation(self) -> int:
        return self._global_gen

    async def candidates(
        self, ns: str, query_vec: np.ndarray, limit: int
    ) -> list[tuple[str, float]]:
        now = time.time()
        bucket = self._data.get(ns, {})
        scored = [
            (entry.id, cosine(query_vec, vec))
            for entry, vec in bucket.values()
            if vec is not None and entry.expires_at > now
        ]
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:limit]

    async def get_many(self, ns: str, ids: list[str]) -> list[CacheEntry]:
        bucket = self._data.get(ns, {})
        now = time.time()
        return [bucket[i][0] for i in ids if i in bucket and bucket[i][0].expires_at > now]

    def _is_current(self, ns: str, generation: CacheGeneration | None) -> bool:
        if generation is None:
            return True
        return generation == CacheGeneration(self._global_gen, self._ns_gen.get(ns, 0))

    async def put(
        self,
        ns: str,
        entry: CacheEntry,
        vec: np.ndarray | None,
        *,
        generation: CacheGeneration | None = None,
    ) -> bool:
        """``vec`` None stores an exact-match-only entry: never a semantic candidate."""
        if not self._is_current(ns, generation):
            return False
        bucket = self._data.setdefault(ns, {})
        bucket[entry.id] = (entry, vec)
        order = self._order.setdefault(ns, [])
        if entry.id in order:
            order.remove(entry.id)
        order.append(entry.id)
        while len(order) > self.max_entries:
            oldest = order.pop(0)
            bucket.pop(oldest, None)
            self._aliases.get(ns, {}).pop(oldest, None)
        return True

    async def put_alias(
        self,
        ns: str,
        query_id: str,
        pointer,
        *,
        ttl_s: int,
        generation: CacheGeneration | None = None,
    ) -> bool:
        if not self._is_current(ns, generation):
            return False
        # Primary entries always win; they are checked first in lookup.
        aliases = self._aliases.setdefault(ns, {})
        aliases[query_id] = pointer
        return True

    async def get_alias(self, ns: str, query_id: str):
        return self._aliases.get(ns, {}).get(query_id)

    async def delete_alias(self, ns: str, query_id: str) -> bool:
        return self._aliases.get(ns, {}).pop(query_id, None) is not None

    async def flush(self, ns: str | None = None) -> int:
        # Bump the epoch before clearing. A writer that captured the old epoch
        # can no longer pass `put`'s check, even if it resumes mid-flush.
        if ns is None:
            self._global_gen += 1
            n = sum(len(b) for b in self._data.values())
            self._data.clear()
            self._order.clear()
            self._aliases.clear()
            return n
        self._ns_gen[ns] = self._ns_gen.get(ns, 0) + 1
        n = len(self._data.pop(ns, {}))
        self._order.pop(ns, None)
        self._aliases.pop(ns, None)
        return n

    async def count(self, ns: str) -> int:
        return len(self._data.get(ns, {}))

    async def alias_count(self, ns: str) -> int:
        return len(self._aliases.get(ns, {}))

    async def count_all(self) -> int:
        return sum(len(b) for b in self._data.values())

    async def alias_count_all(self) -> int:
        return sum(len(b) for b in self._aliases.values())

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        return None


def _as_bytes(value: bytes | str) -> bytes:
    return value if isinstance(value, bytes) else value.encode()


class RedisStore:
    """Bounded brute-force vector index on vanilla Redis.

    Keys are hash-tagged by namespace so a Redis Cluster keeps the index,
    vectors and documents on one slot. At >10k entries per namespace this
    should become a RediSearch KNN index; the store interface is the seam.
    """

    def __init__(
        self,
        url: str,
        *,
        max_entries: int = 2000,
        ttl_s: int = 3600,
        socket_timeout_s: float = 1.0,
    ) -> None:
        if Redis is None:
            raise GatewayError(503, "redis package unavailable", code="redis_unavailable")
        self.client: Redis = Redis.from_url(
            url,
            encoding="utf-8",
            decode_responses=False,
            socket_connect_timeout=socket_timeout_s,
            socket_timeout=socket_timeout_s,
            health_check_interval=15,
        )
        self.max_entries = max_entries
        self.ttl_s = ttl_s

    @staticmethod
    def _keys(ns: str) -> tuple[str, str, str]:
        tag = "{" + ns + "}"
        return (f"gw:sem:{tag}:idx", f"gw:sem:{tag}:vec", f"gw:sem:{tag}:doc")

    @staticmethod
    def _alias_key(ns: str) -> str:
        return f"gw:sem:{{{ns}}}:alias"

    @staticmethod
    def _generation_key(ns: str) -> str:
        return f"gw:semgen:{{{ns}}}:ns"

    @staticmethod
    def _global_generation_key() -> str:
        return "gw:semgen:global"

    @staticmethod
    def _flush_lock_key() -> str:
        return "gw:semgen:flush"

    @staticmethod
    def _writer_key(writer_id: str) -> str:
        # Deliberately outside `gw:sem:*`: a global cache flush scans and
        # deletes that prefix, and it must not erase the writer registry it is
        # about to wait on.
        return f"gw:writer:{writer_id}"

    _WRITER_SCRIPT = """
local v = redis.call('INCRBY', KEYS[1], ARGV[1])
if v <= 0 then
  redis.call('DEL', KEYS[1])
  return 0
end
redis.call('EXPIRE', KEYS[1], ARGV[2])
return v
"""

    async def writer_add(self, writer_id: str, delta: int, ttl_s: int = 120) -> bool:
        """Atomically add/remove a pending job for this gateway process.

        The TTL bounds the damage from a replica that dies mid-job: its key
        expires, so a later flush fails closed after its timeout instead of
        waiting forever on a ghost.
        """
        await self.client.eval(
            self._WRITER_SCRIPT,
            1,
            self._writer_key(writer_id),
            delta,
            max(1, int(ttl_s)),
        )
        return True

    async def writers(self) -> dict[str, int]:
        """Pending background-write jobs across every gateway replica."""
        out: dict[str, int] = {}
        async for raw_key in self.client.scan_iter(match="gw:writer:*", count=200):
            raw = await self.client.get(raw_key)
            if raw is None:
                continue
            count = int(raw)
            if count <= 0:
                continue
            key = raw_key.decode() if isinstance(raw_key, bytes) else raw_key
            out[key.removeprefix("gw:writer:")] = count
        return out

    async def generation(self, ns: str) -> CacheGeneration:
        global_raw, ns_raw = await self.client.mget(
            [self._global_generation_key(), self._generation_key(ns)]
        )
        return CacheGeneration(
            int(global_raw or 0),
            int(ns_raw or 0),
        )

    async def global_generation(self) -> int:
        raw = await self.client.get(self._global_generation_key())
        return int(raw or 0)

    async def ping(self) -> bool:
        return bool(await self.client.ping())

    async def candidates(
        self, ns: str, query_vec: np.ndarray, limit: int
    ) -> list[tuple[str, float]]:
        idx_key, vec_key, _ = self._keys(ns)
        # Without withscores, zrevrange returns member names only.
        ids = cast(list[bytes], await self.client.zrevrange(idx_key, 0, limit - 1))
        if not ids:
            return []
        blobs = await self.client.hmget(vec_key, ids)
        scored: list[tuple[str, float]] = []
        for raw_id, blob in zip(ids, blobs, strict=False):
            if blob is None:
                continue
            vec = np.frombuffer(_as_bytes(blob), dtype=np.float32)
            if vec.shape[0] != query_vec.shape[0]:
                continue
            entry_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
            scored.append((entry_id, cosine(query_vec, vec)))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:limit]

    async def get_many(self, ns: str, ids: list[str]) -> list[CacheEntry]:
        if not ids:
            return []
        _, _, doc_key = self._keys(ns)
        blobs = await self.client.hmget(doc_key, ids)
        out: list[CacheEntry] = []
        now = time.time()
        for blob in blobs:
            if not blob:
                continue
            try:
                entry = CacheEntry.from_json(_as_bytes(blob))
            except Exception:
                continue
            if entry.expires_at > now:
                out.append(entry)
        return out

    # Writes are conditional on both the global flush epoch and the namespace
    # epoch. The check and the write are one Lua script, so a flush cannot
    # interleave between them. A global flush also takes a short lock: writes
    # that arrive while its keyspace scan is in progress are rejected instead
    # of landing in a namespace after that namespace has been cleared.
    _PUT_SCRIPT = """
if redis.call('EXISTS', KEYS[3]) == 1 then return -1 end
local g = redis.call('GET', KEYS[1]) or '0'
local n = redis.call('GET', KEYS[2]) or '0'
if g ~= ARGV[1] or n ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[4], ARGV[3], ARGV[4])
if ARGV[5] ~= '' then redis.call('HSET', KEYS[5], ARGV[3], ARGV[5]) end
redis.call('ZADD', KEYS[6], ARGV[6], ARGV[3])
redis.call('EXPIRE', KEYS[4], ARGV[7])
redis.call('EXPIRE', KEYS[5], ARGV[7])
redis.call('EXPIRE', KEYS[6], ARGV[7])
return 1
"""

    _ALIAS_PUT_SCRIPT = """
if redis.call('EXISTS', KEYS[3]) == 1 then return -1 end
local g = redis.call('GET', KEYS[1]) or '0'
local n = redis.call('GET', KEYS[2]) or '0'
if g ~= ARGV[1] or n ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[4], ARGV[3], ARGV[4])
redis.call('EXPIRE', KEYS[4], ARGV[5])
return 1
"""

    _FLUSH_NS_SCRIPT = """
local n = redis.call('ZCARD', KEYS[1])
redis.call('INCR', KEYS[2])
redis.call('DEL', KEYS[1], KEYS[3], KEYS[4], KEYS[5])
return n
"""

    _FLUSH_ALL_SCRIPT = """
redis.call('INCR', KEYS[1])
redis.call('SET', KEYS[2], '1', 'PX', ARGV[1])
return 1
"""

    async def put(
        self,
        ns: str,
        entry: CacheEntry,
        vec: np.ndarray | None,
        *,
        generation: CacheGeneration | None = None,
    ) -> bool:
        """``vec`` None stores an exact-match-only entry. It is still indexed, so
        it counts toward ``max_entries`` and is evicted like any other; a search
        skips it because it has no vector."""
        idx_key, vec_key, doc_key = self._keys(ns)
        gen = generation if generation is not None else await self.generation(ns)
        ttl = max(self.ttl_s, int(entry.expires_at - time.time())) + 60
        result = await self.client.eval(
            self._PUT_SCRIPT,
            6,
            self._global_generation_key(),
            self._generation_key(ns),
            self._flush_lock_key(),
            doc_key,
            vec_key,
            idx_key,
            gen.global_gen,
            gen.namespace_gen,
            entry.id,
            entry.to_json(),
            b"" if vec is None else vec.astype(np.float32).tobytes(),
            entry.created_at,
            ttl,
        )
        if int(result) != 1:
            return False

        size = int(await self.client.zcard(idx_key))
        if size > self.max_entries:
            victims = await self.client.zrange(idx_key, 0, size - self.max_entries - 1)
            if victims:
                pipe = self.client.pipeline(transaction=False)
                pipe.zrem(idx_key, *victims)
                pipe.hdel(vec_key, *victims)
                pipe.hdel(doc_key, *victims)
                await pipe.execute()
        return True

    async def put_alias(
        self,
        ns: str,
        query_id: str,
        pointer,
        *,
        ttl_s: int,
        generation: CacheGeneration | None = None,
    ) -> bool:
        """Store a query-id → source-id pointer. Never a second answer."""
        alias_key = self._alias_key(ns)
        blob = jsonutil.dumps({"source": pointer.source_id, "similarity": pointer.similarity})
        gen = generation if generation is not None else await self.generation(ns)
        result = await self.client.eval(
            self._ALIAS_PUT_SCRIPT,
            4,
            self._global_generation_key(),
            self._generation_key(ns),
            self._flush_lock_key(),
            alias_key,
            gen.global_gen,
            gen.namespace_gen,
            query_id,
            blob,
            max(ttl_s, 60),
        )
        return int(result) == 1

    async def get_alias(self, ns: str, query_id: str):
        raw = await self.client.hget(self._alias_key(ns), query_id)
        if not raw:
            return None
        try:
            obj = jsonutil.loads(raw)
            return AliasPointer(source_id=str(obj["source"]), similarity=float(obj["similarity"]))
        except Exception:
            return None

    async def delete_alias(self, ns: str, query_id: str) -> bool:
        return bool(await self.client.hdel(self._alias_key(ns), query_id))

    async def flush(self, ns: str | None = None) -> int:
        if ns is not None:
            idx_key, vec_key, doc_key = self._keys(ns)
            return int(
                await self.client.eval(
                    self._FLUSH_NS_SCRIPT,
                    5,
                    idx_key,
                    self._generation_key(ns),
                    vec_key,
                    doc_key,
                    self._alias_key(ns),
                )
            )

        # The barrier is set before the scan and removed only after every cache
        # key has been deleted. Old writes fail the epoch check forever. Writes
        # that arrive during the scan are rejected by the barrier rather than
        # being deleted after their own request completed.
        await self.client.eval(
            self._FLUSH_ALL_SCRIPT,
            2,
            self._global_generation_key(),
            self._flush_lock_key(),
            60_000,
        )
        removed = 0
        try:
            async for key in self.client.scan_iter(match="gw:sem:*", count=500):
                if key.endswith(b":idx"):
                    removed += int(await self.client.zcard(key))
                await self.client.delete(key)
        finally:
            await self.client.delete(self._flush_lock_key())
        return removed

    async def count(self, ns: str) -> int:
        idx_key, _, _ = self._keys(ns)
        return int(await self.client.zcard(idx_key))

    async def alias_count(self, ns: str) -> int:
        return int(await self.client.hlen(self._alias_key(ns)))

    async def count_all(self) -> int:
        total = 0
        async for key in self.client.scan_iter(match="gw:sem:*:idx", count=500):
            total += int(await self.client.zcard(key))
        return total

    async def alias_count_all(self) -> int:
        total = 0
        async for key in self.client.scan_iter(match="gw:sem:*:alias", count=500):
            total += int(await self.client.hlen(key))
        return total

    async def close(self) -> None:
        await self.client.aclose()
