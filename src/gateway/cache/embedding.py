from __future__ import annotations

import asyncio
import hashlib
import itertools
import logging
import math
import re
import time
from collections import Counter
from typing import Protocol

import httpx
import numpy as np

from ..config import Settings

log = logging.getLogger("gateway.embedding")

_WORD = re.compile(r"[a-z0-9]+")


class EmbeddingProvider(Protocol):
    id: str
    dim: int

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]: ...

    async def close(self) -> None: ...


def _normalize(vec: np.ndarray) -> np.ndarray:
    vec = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 0 else vec


class HashingEmbedder:
    """Dependency-free lexical baseline (signed hashing + bigrams).

    This is intentionally *not* called semantic: it exists so the gateway runs
    with zero model downloads and so evaluation has a floor to compare against.
    """

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim
        self.id = f"hashing:{dim}:v1"

    @staticmethod
    def _stem(word: str) -> str:
        if len(word) > 4 and word.endswith("ies"):
            return word[:-3] + "y"
        if len(word) > 4 and word.endswith("es") and not word.endswith("ses"):
            return word[:-2]
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            return word[:-1]
        return word

    def _features(self, text: str) -> list[str]:
        words = [self._stem(w) for w in _WORD.findall(text)]
        feats = list(words)
        feats += [f"{a}_{b}" for a, b in itertools.pairwise(words)]
        for w in words:
            if len(w) > 4:
                feats += [f"#{w[i : i + 3]}" for i in range(len(w) - 2)]
        return feats

    def _embed_one(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        counts = Counter(self._features(text))
        for feat, count in counts.items():
            digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
            h = int.from_bytes(digest, "big")
            idx = h % self.dim
            sign = 1.0 if (h >> 63) & 1 else -1.0
            vec[idx] += sign * (1.0 + math.log(count))
        return _normalize(vec)

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        return [self._embed_one(t) for t in texts]

    async def close(self) -> None:
        return None


class FastEmbedProvider:
    def __init__(self, model_name: str) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name=model_name)
        self._lock = asyncio.Lock()
        probe = self._embed_sync(["dimension probe"])
        self.dim = int(probe[0].shape[0])
        self.id = f"fastembed:{model_name}:{self.dim}:v1"

    def _embed_sync(self, texts: list[str]) -> list[np.ndarray]:
        out = [np.asarray(v, dtype=np.float32) for v in self._model.embed(texts)]
        return [_normalize(v) for v in out]

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        async with self._lock:
            return await asyncio.to_thread(self._embed_sync, texts)

    async def close(self) -> None:
        return None


class OllamaEmbedProvider:
    def __init__(self, base_url: str, model: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        self.dim = 0
        self.id = f"ollama:{model}:dim{self.dim}:v1"

    async def _probe(self) -> None:
        vecs = await self.embed_batch(["dimension probe"])
        self.dim = int(vecs[0].shape[0])
        self.id = f"ollama:{self.model}:{self.dim}:v1"

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        resp = await self._client.post(
            f"{self.base_url}/api/embed", json={"model": self.model, "input": texts}
        )
        resp.raise_for_status()
        data = resp.json()
        return [_normalize(np.asarray(v, dtype=np.float32)) for v in data["embeddings"]]

    async def close(self) -> None:
        await self._client.aclose()


class OpenAIEmbedProvider:
    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.dim = 0
        self.id = f"openai:{model}:dim{self.dim}:v1"
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0), headers={"authorization": f"Bearer {api_key}"}
        )

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        resp = await self._client.post(
            f"{self.base_url}/v1/embeddings", json={"model": self.model, "input": texts}
        )
        resp.raise_for_status()
        data = resp.json()
        items = sorted(data["data"], key=lambda d: d["index"])
        vecs = [_normalize(np.asarray(d["embedding"], dtype=np.float32)) for d in items]
        if not self.dim:
            self.dim = int(vecs[0].shape[0])
            self.id = f"openai:{self.model}:{self.dim}:v1"
        return vecs

    async def close(self) -> None:
        await self._client.aclose()


class EmbeddingBatcher:
    """Micro-batches embedding calls arriving within a few milliseconds.

    Embedding is cheap but not free; batching turns N provider round-trips
    into one and keeps the cache off the critical path. Latency budget is
    explicit (`window_ms`), so a lone request never waits for a full batch.
    """

    def __init__(
        self,
        provider: EmbeddingProvider,
        window_ms: float = 8.0,
        max_batch: int = 32,
        on_batch=None,
        on_wait=None,
        on_drop=None,
    ) -> None:
        self.provider = provider
        self.window_s = max(0.0, window_ms / 1000.0)
        self.max_batch = max(1, max_batch)
        self._queue: asyncio.Queue[tuple[str, asyncio.Future]] = asyncio.Queue()
        self._task: asyncio.Task | None = None
        self._closed = False
        self._on_batch = on_batch
        self._on_wait = on_wait
        self._on_drop = on_drop

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="embedding-batcher")

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            text, future = await self._queue.get()
            batch: list[tuple[str, asyncio.Future]] = [(text, future)]
            deadline = loop.time() + self.window_s
            while len(batch) < self.max_batch:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                try:
                    item = await asyncio.wait_for(self._queue.get(), timeout=remaining)
                except TimeoutError:
                    break
                batch.append(item)
            # A lookup that already timed out has a cancelled future. Do not
            # spend an embedding call on it: under budget pressure those
            # abandoned texts otherwise occupy the embedder and delay the
            # requests that are still waiting.
            live = [(text, fut) for text, fut in batch if not fut.done()]
            dropped = len(batch) - len(live)
            if dropped and self._on_drop:
                self._on_drop(dropped)
            if not live:
                continue
            batch = live
            if self._on_batch:
                self._on_batch(len(batch))
            try:
                vecs = await self.provider.embed_batch([b[0] for b in batch])
                if len(vecs) != len(batch):
                    raise RuntimeError("embedding provider returned wrong batch size")
                for (_, fut), vec in zip(batch, vecs, strict=False):
                    if not fut.done():
                        fut.set_result(vec)
            except asyncio.CancelledError:
                for _, fut in batch:
                    if not fut.done():
                        fut.set_exception(RuntimeError("embedding service shutting down"))
                raise
            except Exception as exc:
                log.warning("embedding batch failed: %s", exc)
                for _, fut in batch:
                    if not fut.done():
                        fut.set_exception(exc)

    async def embed(self, text: str) -> np.ndarray:
        if self._closed:
            raise RuntimeError("embedding service closed")
        await self.start()
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        queued = time.perf_counter()
        await self._queue.put((text, fut))
        vec = await fut
        if self._on_wait:
            self._on_wait(time.perf_counter() - queued)
        return vec

    def qsize(self) -> int:
        return self._queue.qsize()

    async def embed_many(self, texts: list[str]) -> list[np.ndarray]:
        return list(await asyncio.gather(*(self.embed(t) for t in texts)))

    async def close(self) -> None:
        self._closed = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        await self.provider.close()


async def _try_fastembed(model: str) -> EmbeddingProvider:
    return await asyncio.to_thread(FastEmbedProvider, model)


async def _try_ollama(base_url: str, model: str) -> EmbeddingProvider:
    provider = OllamaEmbedProvider(base_url, model)
    await provider._probe()
    return provider


class RemoteEmbedder:
    """Client for the standalone embedding service.

    Same model on the wire means the same vectors and the same namespace,
    so flipping a deployment from in-process to remote does not cold-start
    the cache. Failures surface as exceptions; the cache treats those as a
    bypass and traffic still goes upstream.
    """

    def __init__(
        self,
        url: str,
        *,
        model: str = "BAAI/bge-small-en-v1.5",
        timeout_s: float = 2.0,
        token: str = "",
        dim: int | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        # No keep-alive: a pooled connection is pinned by kube-proxy to one
        # embedding pod for its lifetime. With two gateway replicas that can
        # leave both batches on the same pod and the other pod idle, halving
        # embedding capacity in a way that shows up as budget skips. A fresh
        # connection per batch is a local TCP handshake (sub-millisecond) and
        # spreads batches across replicas.
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s, connect=1.0),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=0),
            headers={"authorization": f"Bearer {token}"} if token else {},
        )
        self.dim = dim or 0
        # Keep the in-process id shape so a remote/in-process swap does not
        # silently partition the cache.
        self.id = f"fastembed:{model}:{self.dim}:v1"

    async def _probe(self) -> None:
        vecs = await self.embed_batch(["dimension probe"])
        self.dim = int(vecs[0].shape[0])
        self.id = f"fastembed:{self.model}:{self.dim}:v1"

    async def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        resp = await self._client.post(f"{self.url}/embed", json={"texts": list(texts)})
        if resp.status_code == 429:
            raise RuntimeError("embedding service overloaded")
        resp.raise_for_status()
        data = resp.json()
        vecs = [_normalize(np.asarray(v, dtype=np.float32)) for v in data["vectors"]]
        if not self.dim and vecs:
            self.dim = int(vecs[0].shape[0])
            self.id = f"fastembed:{self.model}:{self.dim}:v1"
        return vecs

    async def close(self) -> None:
        await self._client.aclose()


async def _try_remote(settings: Settings) -> RemoteEmbedder:
    if not settings.embedding_url:
        raise RuntimeError("no embedding url")
    provider = RemoteEmbedder(
        settings.embedding_url,
        model=settings.embedding_model or "BAAI/bge-small-en-v1.5",
        timeout_s=settings.embedding_timeout_s,
        token=settings.embedding_token,
        dim=settings.embedding_dim,
    )
    await provider._probe()
    return provider


async def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    choice = settings.embedding_provider
    if choice == "hashing":
        return HashingEmbedder(settings.embedding_dim)
    provider: EmbeddingProvider
    if choice == "remote" or (choice == "auto" and settings.embedding_url):
        try:
            provider = await _try_remote(settings)
            log.info("embedding provider: %s via %s", provider.id, settings.embedding_url)
            return provider
        except Exception as exc:
            log.warning("remote embeddings unavailable (%s); trying in-process", exc)
            if choice == "remote":
                raise
    if choice == "fastembed":
        # Explicit choice: fail loudly. "auto" falls through to the chain below.
        return await _try_fastembed(settings.embedding_model)
    if choice == "ollama":
        return await _try_ollama(settings.embedding_base_url, settings.embedding_model)
    if choice == "openai":
        provider = OpenAIEmbedProvider(
            settings.embedding_base_url, "unused", settings.embedding_model
        )
        await provider.embed_batch(["probe"])
        return provider

    # auto: best available, with an explicit, observable fallback chain.
    try:
        provider = await _try_fastembed(settings.embedding_model)
        log.info("embedding provider: %s", provider.id)
        return provider
    except Exception as exc:
        log.warning("fastembed unavailable (%s); trying ollama", exc)
    try:
        provider = await _try_ollama(settings.embedding_base_url, "nomic-embed-text")
        log.info("embedding provider: %s", provider.id)
        return provider
    except Exception as exc:
        log.warning("ollama embeddings unavailable (%s); using hashing fallback", exc)
    provider = HashingEmbedder(settings.embedding_dim)
    log.warning("embedding provider: %s (lexical fallback)", provider.id)
    return provider
