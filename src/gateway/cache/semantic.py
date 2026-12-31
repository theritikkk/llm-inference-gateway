from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid
from dataclasses import dataclass

import numpy as np

from ..config import Settings
from ..metrics import GatewayMetrics
from ..stats import Stats
from .embedding import EmbeddingBatcher
from .store import AliasPointer, CacheEntry, CacheGeneration
from .text import guard_reason

log = logging.getLogger("gateway.cache")


@dataclass(slots=True)
class LookupResult:
    result: str  # hit | miss | bypass | disabled | error
    entry: CacheEntry | None = None
    similarity: float | None = None
    second_similarity: float | None = None
    nearest_id: str | None = None
    reason: str | None = None
    vector: np.ndarray | None = None
    lookup_ms: float = 0.0

    @property
    def hit(self) -> bool:
        return self.entry is not None


class CacheWriter:
    """Bounded background queue for cache writes whose vector is missing.

    A lookup abandoned by the time budget has no vector, so the response cannot
    be stored on the request path without blocking on an embedding. This queue
    computes it afterwards. It is bounded and drops on overflow: a slow embedder
    must not grow an unbounded backlog.
    """

    def __init__(self, cache: SemanticCache, workers: int = 2, maxsize: int = 256) -> None:
        self.cache = cache
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._workers = workers
        self._tasks: list[asyncio.Task] = []
        self._pending = 0
        self._idle = asyncio.Event()
        self._idle.set()
        # Identifies this process in the shared writer registry. The host and
        # pid make a stuck writer attributable; the suffix keeps two writers in
        # one process (tests) distinct.
        self.id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    async def start(self) -> None:
        for i in range(max(1, self._workers)):
            self._tasks.append(asyncio.create_task(self._run(i), name=f"cache-writer-{i}"))

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._tasks.clear()
        # Jobs still queued when the process stops never reach `_run`; release
        # their shared slots so the registry does not look busy until the TTL.
        while True:
            try:
                job = self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if job.pop("_writer_tracked", False):
                await self._untrack()
            self._finished()

    async def enqueue(self, **job) -> bool:
        """Queue a write tagged with the cache epoch captured by the request.

        The pipeline captures the epoch before the lookup, so a flush that
        happens anywhere between request start and this enqueue invalidates
        the write. Reading the epoch here instead would let a request that
        started before a flush write after it, because it would see the new
        epoch.

        The shared registry is incremented before the job becomes visible to a
        worker, so a flush can never observe zero writers while this job is
        about to run. If registration fails the write is dropped: running it
        untracked would make a cluster-wide drain lie.
        """
        if job.get("generation") is None:
            try:
                job["generation"] = await self.cache.generation(job["namespace"])
            except Exception as exc:
                log.warning("could not read cache generation; dropping write: %s", exc)
                self.cache.stats.incr("cache_write_dropped")
                return False
        try:
            await self.cache.writer_add(self.id, 1)
        except Exception as exc:
            log.warning("could not register background write; dropping it: %s", exc)
            self.cache.stats.incr("cache_write_dropped")
            return False
        job["_writer_tracked"] = True
        try:
            self.queue.put_nowait(job)
        except asyncio.QueueFull:
            await self._untrack()
            self.cache.stats.incr("cache_write_dropped")
            return False
        self._pending += 1
        self._idle.clear()
        return True

    def qsize(self) -> int:
        return self.queue.qsize()

    @property
    def pending(self) -> int:
        """Jobs queued or currently being written, not just queue depth."""
        return self._pending

    async def pending_by_writer(self) -> dict[str, int]:
        """Pending jobs across every replica, from the shared registry."""
        try:
            writers = await self.cache.writers()
        except Exception as exc:
            log.warning("could not read writer registry: %s", exc)
            return {}
        return {k: v for k, v in writers.items() if v > 0}

    async def drain(self, timeout_s: float = 30.0) -> bool:
        """Wait until no replica has a background write left.

        The local counter alone is not enough: a flush request reaches one
        replica, while the other replica's writer keeps embedding the previous
        arm's jobs. Those jobs are already stale, but they still compete for
        the embedder with the next measurement. The shared registry makes the
        flush wait for them too.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout_s)
        while self._pending > 0:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            try:
                await asyncio.wait_for(self._idle.wait(), timeout=remaining)
            except TimeoutError:
                return False
        while True:
            writers = await self.pending_by_writer()
            if not writers:
                return self._pending == 0
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(0.05, remaining))

    async def _untrack(self) -> None:
        try:
            await self.cache.writer_add(self.id, -1)
        except Exception as exc:
            log.warning("could not release writer slot: %s", exc)

    def _finished(self) -> None:
        self._pending = max(0, self._pending - 1)
        if self._pending == 0:
            self._idle.set()

    async def _run(self, idx: int) -> None:
        while True:
            job = await self.queue.get()
            tracked = job.pop("_writer_tracked", False)
            try:
                generation = job.get("generation")
                if generation is not None:
                    current = await self.cache.generation(job["namespace"])
                    if current != generation:
                        # Drop before embedding. Waiting until `store` would
                        # spend the embedder on work a flush already invalidated,
                        # which can starve the next arm's first-sight lookups.
                        self.cache.stats.incr("cache_stale_writes")
                        continue
                await self.cache.store(**job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("background cache write failed: %s", exc)
            finally:
                if tracked:
                    await self._untrack()
                self._finished()


class SemanticCache:
    def __init__(
        self,
        settings: Settings,
        store,
        embedder: EmbeddingBatcher,
        metrics: GatewayMetrics,
        stats: Stats,
    ) -> None:
        self.settings = settings
        self.backend = store
        self.embedder = embedder
        self.metrics = metrics
        self.stats = stats

    @property
    def provider_id(self) -> str:
        return self.embedder.provider.id

    def namespace(self, model: str, tenant: str, system_fp: str) -> str:
        scope = tenant if self.settings.cache_scope == "tenant" else "global"
        raw = f"v1|{self.provider_id}|{model}|{scope}|{system_fp}"
        return raw.replace("{", "(").replace("}", ")").replace("|", ":")

    async def embed(self, text: str) -> np.ndarray:
        return await self.embedder.embed(text)

    async def lookup_exact(self, namespace: str, text: str) -> LookupResult | None:
        """Exact and alias lookup. No embedding, so it is always cheap.

        Returns None when nothing matched, so the caller can decide whether to
        spend the embedding budget. This is deliberately outside any timeout:
        a budget that also covers a Redis HMGET can abandon a guaranteed hit.
        """
        started = time.perf_counter()
        try:
            exact = await self.backend.get_many(namespace, [_entry_id(namespace, text)])
            if exact:
                elapsed = time.perf_counter() - started
                self.metrics.cache_events.labels(result="hit").inc()
                self.metrics.cache_similarity.labels(result="hit").observe(1.0)
                self.metrics.cache_lookup_seconds.observe(elapsed)
                return LookupResult(
                    "hit",
                    entry=exact[0],
                    similarity=1.0,
                    reason="exact",
                    vector=None,
                    lookup_ms=elapsed * 1000,
                )
            pointer = await self.backend.get_alias(namespace, _entry_id(namespace, text))
            if pointer is not None:
                aliased = await self.backend.get_many(namespace, [pointer.source_id])
                if aliased:
                    elapsed = time.perf_counter() - started
                    self.metrics.cache_events.labels(result="hit").inc()
                    self.metrics.cache_similarity.labels(result="hit").observe(
                        max(0.0, pointer.similarity)
                    )
                    self.metrics.cache_lookup_seconds.observe(elapsed)
                    return LookupResult(
                        "hit",
                        entry=aliased[0],
                        similarity=pointer.similarity,
                        reason="alias",
                        vector=None,
                        lookup_ms=elapsed * 1000,
                    )
        except Exception as exc:
            log.warning("exact cache lookup failed: %s", exc)
        return None

    async def lookup_semantic(self, namespace: str, text: str) -> LookupResult:
        """Embed and search. This is the part the time budget applies to."""
        started = time.perf_counter()
        try:
            vec = await self.embed(text)
        except Exception as exc:
            log.warning("embedding failed, bypassing cache: %s", exc)
            self.stats.incr("cache_errors")
            self.metrics.cache_events.labels(result="error").inc()
            self.metrics.embedding_errors.inc()
            return LookupResult("error", reason="embedding_error")
        return await self.lookup_vector(namespace, text, vec, started)

    async def lookup(
        self, namespace: str, text: str, *, vector: np.ndarray | None = None
    ) -> LookupResult:
        exact = await self.lookup_exact(namespace, text)
        if exact is not None:
            return exact
        if vector is not None:
            return await self.lookup_vector(namespace, text, vector)
        return await self.lookup_semantic(namespace, text)

    async def lookup_vector(
        self, namespace: str, text: str, vec: np.ndarray, started: float | None = None
    ) -> LookupResult:
        started = started or time.perf_counter()
        try:
            cands = await self.backend.candidates(namespace, vec, self.settings.cache_candidates)
        except Exception as exc:
            log.warning("cache lookup failed, treating as miss: %s", exc)
            self.stats.incr("cache_errors")
            self.metrics.cache_events.labels(result="error").inc()
            return LookupResult("error", reason="store_error", vector=vec)

        if not cands:
            self.metrics.cache_events.labels(result="miss").inc()
            self.metrics.cache_lookup_seconds.observe(time.perf_counter() - started)
            return LookupResult("miss", reason="empty", vector=vec)

        best_id, best_sim = cands[0]
        second = cands[1][1] if len(cands) > 1 else None
        self.metrics.cache_similarity.labels(result="miss").observe(max(0.0, best_sim))

        try:
            docs = await self.backend.get_many(namespace, [cid for cid, _ in cands[:3]])
        except Exception as exc:
            log.warning("cache doc fetch failed: %s", exc)
            docs = []

        sim_by_id = {cid: sim for cid, sim in cands}
        entry = None
        reason = "below_threshold"
        guard_seen: str | None = None
        for doc in docs:
            sim = sim_by_id.get(doc.id, 0.0)
            if sim < self.settings.cache_threshold:
                if guard_seen is None:
                    reason = "below_threshold"
                break
            guard = guard_reason(text, doc.text)
            if guard:
                guard_seen = guard
                reason = guard
                self.metrics.cache_events.labels(result="guard_reject").inc()
                continue
            if (
                self.settings.cache_ambiguity_margin > 0
                and second is not None
                and second >= self.settings.cache_threshold
                and best_sim - second < self.settings.cache_ambiguity_margin
            ):
                reason = "ambiguous"
                self.metrics.cache_events.labels(result="ambiguous").inc()
                break
            entry = doc
            break

        elapsed = time.perf_counter() - started
        self.metrics.cache_lookup_seconds.observe(elapsed)
        if entry is None:
            self.metrics.cache_events.labels(result="miss").inc()
            return LookupResult(
                "miss",
                similarity=best_sim,
                second_similarity=second,
                nearest_id=best_id,
                reason=reason,
                vector=vec,
                lookup_ms=elapsed * 1000,
            )

        self.metrics.cache_similarity.labels(result="hit").observe(max(0.0, best_sim))
        self.metrics.cache_events.labels(result="hit").inc()
        return LookupResult(
            "hit",
            entry=entry,
            similarity=best_sim,
            second_similarity=second,
            nearest_id=best_id,
            reason="semantic",
            vector=vec,
            lookup_ms=elapsed * 1000,
        )

    async def store(
        self,
        namespace: str,
        text: str,
        response: str,
        *,
        finish_reason: str,
        prompt_tokens: int,
        completion_tokens: int,
        backend: str,
        model: str,
        vector=None,
        generation: CacheGeneration | None = None,
        exact_only: bool = False,
    ) -> bool:
        """Store a complete answer under its exact prompt, with a vector if possible.

        When the embedding fails (or the caller knows the embedder is failing and
        passes ``exact_only``), the entry is still stored without a vector: an
        exact repeat of the prompt is then a hit, and only paraphrase matching is
        lost for this entry. Without this, an embedder that is down or overloaded
        would also turn off the exact cache, which needs no embedding at all.
        """
        if finish_reason != "stop" or not response:
            return False
        if not (self.settings.cache_min_chars <= len(response) <= self.settings.cache_max_chars):
            return False
        try:
            # Capture the epoch before the embedding. A flush during the embed
            # must invalidate this write, not be missed by it.
            gen = generation if generation is not None else await self.generation(namespace)
        except Exception as exc:
            log.warning("cache generation read failed: %s", exc)
            self.stats.incr("cache_errors")
            return False
        now = time.time()
        entry = CacheEntry(
            id=_entry_id(namespace, text),
            text=text,
            response=response,
            finish_reason=finish_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            backend=backend,
            model=model,
            created_at=now,
            expires_at=now + self.settings.cache_ttl_s,
        )
        vec = vector
        if vec is None and not exact_only:
            try:
                vec = await self.embed(text)
            except Exception as exc:
                log.warning("embedding failed, storing for exact match only: %s", exc)
                self.metrics.embedding_errors.inc()
        if vec is None:
            self.stats.incr("cache_exact_only_stores")
        try:
            stored = await self.backend.put(namespace, entry, vec, generation=gen)
        except Exception as exc:
            log.warning("cache store failed: %s", exc)
            self.stats.incr("cache_errors")
            self.metrics.cache_events.labels(result="error").inc()
            return False
        if not stored:
            # A flush landed while this write was queued or embedding. Dropping
            # it is the whole point of the generation fence.
            self.stats.incr("cache_stale_writes")
            return False
        self.stats.incr("cache_stores")
        self.metrics.cache_events.labels(result="store").inc()
        return True

    async def store_alias(
        self,
        namespace: str,
        text: str,
        source: CacheEntry,
        *,
        similarity: float | None = None,
        generation: CacheGeneration | None = None,
    ) -> bool:
        """Memoize a semantic hit under the query that produced it.

        The alias is a pointer, not a copy. A primary entry with the same
        query id always wins, so a stored canonical can never be shadowed by
        a later paraphrase match. Aliases are never added to the vector index,
        so they cannot widen the collision surface.

        Aliases expire sooner than the entry they point at: a wrong semantic
        hit that became an alias would otherwise turn a one-time error into a
        permanent, exact-looking one.
        """
        if not text or not source.response or source.finish_reason != "stop":
            return False
        query_id = _entry_id(namespace, text)
        try:
            if generation is None:
                generation = await self.generation(namespace)
            # A primary stored prompt wins over any alias.
            existing = await self.backend.get_many(namespace, [query_id])
            if existing:
                return False
            ok = await self.backend.put_alias(
                namespace,
                query_id,
                AliasPointer(
                    source_id=source.id,
                    similarity=float(similarity if similarity is not None else 1.0),
                ),
                ttl_s=self.settings.cache_alias_ttl_s,
                generation=generation,
            )
        except Exception as exc:
            log.warning("cache alias store failed: %s", exc)
            self.stats.incr("cache_alias_errors")
            return False
        if not ok:
            self.stats.incr("cache_stale_writes")
            return False
        self.stats.incr("cache_aliases")
        return True

    async def delete_alias(self, namespace: str, text: str) -> bool:
        """Remove a bad alias. The primary entry it points at is untouched."""
        query_id = _entry_id(namespace, text)
        try:
            removed = await self.backend.delete_alias(namespace, query_id)
        except Exception as exc:
            log.warning("cache alias delete failed: %s", exc)
            return False
        if removed:
            self.stats.incr("cache_alias_deletes")
        return bool(removed)

    async def flush(self, namespace: str | None = None) -> int:
        return await self.backend.flush(namespace)

    async def generation(self, namespace: str) -> CacheGeneration:
        return await self.backend.generation(namespace)

    async def writer_add(self, writer_id: str, delta: int) -> bool:
        return await self.backend.writer_add(writer_id, delta)

    async def writers(self) -> dict[str, int]:
        return await self.backend.writers()

    async def global_generation(self) -> int:
        return await self.backend.global_generation()

    async def count(self, namespace: str) -> int:
        return await self.backend.count(namespace)

    async def alias_count(self, namespace: str) -> int:
        return await self.backend.alias_count(namespace)

    async def count_all(self) -> int:
        return await self.backend.count_all()

    async def alias_count_all(self) -> int:
        return await self.backend.alias_count_all()

    async def ping(self) -> bool:
        return await self.backend.ping()


def _entry_id(namespace: str, text: str) -> str:
    import hashlib

    return hashlib.sha256(f"{namespace}\x00{text}".encode()).hexdigest()[:24]
