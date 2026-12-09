"""Standalone embedding service.

The gateway used to embed in-process. That put ONNX on the same event loop
as SSE framing and made TTFT of a semantic hit a function of CPU steal.
This service owns the model, its queue, and its metrics so the two can be
measured — and scaled — independently.

Run:
    python services/embedding/main.py --port 8100

Protocol:
    POST /embed {"texts": ["...", ...]}
      -> {"vectors": [[...]], "id": "...", "dim": 384,
          "meta": {"queued_ms": ..., "infer_ms": ..., "batch": n}}

Auth: if EMBEDDING_TOKEN is set, requests must send `authorization: Bearer <token>`.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any

import numpy as np
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from pydantic import BaseModel, Field

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("embedding-svc")

MODEL = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
TOKEN = os.environ.get("EMBEDDING_TOKEN", "")
WORKERS = int(os.environ.get("EMBEDDING_WORKERS", "1"))
QUEUE_MAX = int(os.environ.get("EMBEDDING_QUEUE_MAX", "256"))
BATCH_MAX = int(os.environ.get("EMBEDDING_BATCH_MAX", "8"))
WINDOW_MS = float(os.environ.get("EMBEDDING_WINDOW_MS", "4"))
TIMEOUT_S = float(os.environ.get("EMBEDDING_INFER_TIMEOUT_S", "10"))


class Overloaded(Exception):
    """The queue is full or the service is shutting down: retry later (429)."""


class EmbedBody(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=64)


class _Item:
    __slots__ = ("future", "queued_at", "text")

    def __init__(self, text: str, future: asyncio.Future) -> None:
        self.text = text
        self.future = future
        self.queued_at = time.perf_counter()


def _normalize(vec: np.ndarray) -> np.ndarray:
    vec = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 0 else vec


class FastEmbed:
    """Same model + L2 normalize as the gateway's in-process provider.

    Keeping the id identical (`fastembed:<model>:<dim>:v1`) means a
    deployment can move embeddings out-of-process without partitioning
    the semantic cache.
    """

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


class Engine:
    """One FastEmbed model, a bounded queue, and windowed micro-batches.

    `workers` does not load N models. ONNX already uses the cores; a second
    worker would only add memory. The knob exists so a measurement can prove
    that adding in-process workers does not help on one CPU.
    """

    def __init__(self) -> None:
        self.provider = FastEmbed(MODEL)
        self.queue: asyncio.Queue[_Item] = asyncio.Queue(maxsize=QUEUE_MAX)
        self._tasks: list[asyncio.Task] = []
        self._closing = False

    async def start(self) -> None:
        for i in range(max(1, WORKERS)):
            self._tasks.append(asyncio.create_task(self._worker(i), name=f"embed-worker-{i}"))

    async def close(self) -> None:
        self._closing = True
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        return None

    async def embed(self, texts: list[str]) -> tuple[list[np.ndarray], dict[str, Any]]:
        if self._closing:
            raise Overloaded("embedding service shutting down")
        loop = asyncio.get_running_loop()
        items = [_Item(t, loop.create_future()) for t in texts]
        try:
            for item in items:
                self.queue.put_nowait(item)
        except asyncio.QueueFull:
            for item in items:
                if not item.future.done():
                    item.future.cancel()
            raise Overloaded("queue full") from None
        results = await asyncio.gather(*(i.future for i in items))
        queued_ms = (time.perf_counter() - items[0].queued_at) * 1000
        return list(results), {
            "queued_ms": round(queued_ms, 2),
            "batch": len(items),
            "workers": WORKERS,
        }

    async def _worker(self, idx: int) -> None:
        loop = asyncio.get_running_loop()
        while not self._closing:
            item = await self.queue.get()
            batch = [item]
            deadline = loop.time() + WINDOW_MS / 1000.0
            while len(batch) < BATCH_MAX:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                try:
                    nxt = await asyncio.wait_for(self.queue.get(), remaining)
                    batch.append(nxt)
                except TimeoutError:
                    break
            started = time.perf_counter()
            live = [b for b in batch if not b.future.done()]
            if len(live) != len(batch):
                DROPPED.inc(len(batch) - len(live))
                batch = live
            if not batch:
                # Every caller timed out while this batch waited. Skip the
                # inference instead of spending the embedder on dead work.
                continue
            texts = [b.text for b in batch]
            try:
                vecs = await asyncio.wait_for(self.provider.embed_batch(texts), timeout=TIMEOUT_S)
            except asyncio.CancelledError:
                for b in batch:
                    if not b.future.done():
                        b.future.cancel()
                raise
            except Exception as exc:
                log.warning("embed batch failed (%s texts): %s", len(texts), exc)
                for b in batch:
                    if not b.future.done():
                        b.future.set_exception(exc)
                continue
            infer_ms = (time.perf_counter() - started) * 1000
            if len(vecs) != len(batch):
                for b in batch:
                    if not b.future.done():
                        b.future.set_exception(RuntimeError("wrong batch size"))
                continue
            INFER.labels(worker=str(idx)).observe(infer_ms / 1000)
            QUEUE.observe((time.perf_counter() - batch[0].queued_at) / 1000)
            BATCH.observe(len(batch))
            for b, vec in zip(batch, vecs):
                if not b.future.done():
                    b.future.set_result(vec)


registry = CollectorRegistry(auto_describe=True)
QUEUE = Histogram(
    "embedding_queue_seconds",
    "Time from enqueue to result",
    buckets=(0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1.0),
    registry=registry,
)
INFER = Histogram(
    "embedding_infer_seconds",
    "Model time for a batch",
    ["worker"],
    buckets=(0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1.0),
    registry=registry,
)
BATCH = Histogram(
    "embedding_batch_size",
    "Texts per inference call",
    buckets=(1, 2, 4, 6, 8, 16, 32, 64),
    registry=registry,
)
DROPPED = Counter(
    "embedding_dropped_total",
    "Items whose caller cancelled before inference",
    registry=registry,
)
REQUESTS = Counter(
    "embedding_requests_total",
    "HTTP embed requests",
    ["outcome"],
    registry=registry,
)
QUEUE_DEPTH = Gauge("embedding_queue_depth", "Items waiting in the queue", registry=registry)
MODEL_INFO = Gauge("embedding_model_info", "1 when the model is loaded", registry=registry)


engine: Engine | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global engine
    engine = Engine()
    await engine.start()
    MODEL_INFO.set(1)
    log.info(
        "embedding service ready model=%s workers=%s dim=%s",
        MODEL,
        WORKERS,
        engine.provider.dim,
    )
    try:
        yield
    finally:
        MODEL_INFO.set(0)
        await engine.close()


app = FastAPI(title="Embedding Service", lifespan=lifespan, docs_url=None, redoc_url=None)


def _authed(request: Request) -> bool:
    if not TOKEN:
        return True
    # Constant-time, like the gateway's own token checks.
    return hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {TOKEN}")


@app.get("/health")
async def health():
    return {"status": "ok", "model": MODEL, "workers": WORKERS}


@app.get("/readyz")
async def readyz():
    if engine is None:
        return JSONResponse({"status": "loading"}, status_code=503)
    return {"status": "ready", "dim": engine.provider.dim, "id": engine.provider.id}


@app.get("/metrics")
async def metrics():
    if engine is not None:
        QUEUE_DEPTH.set(engine.queue.qsize())
    return Response(content=generate_latest(registry), media_type="text/plain; version=0.0.4")


@app.post("/embed")
async def embed(body: EmbedBody, request: Request):
    if not _authed(request):
        REQUESTS.labels(outcome="unauthorized").inc()
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if engine is None:
        REQUESTS.labels(outcome="unavailable").inc()
        return JSONResponse({"error": "not ready"}, status_code=503)
    if engine.queue.qsize() + len(body.texts) > QUEUE_MAX:
        REQUESTS.labels(outcome="overload").inc()
        return JSONResponse(
            {"error": "queue full", "retry_after_ms": 25},
            status_code=429,
            headers={"retry-after": "1"},
        )
    started = time.perf_counter()
    try:
        vecs, meta = await engine.embed(body.texts)
    except Overloaded as exc:
        # Only real backpressure is a 429. A model failure used to land here
        # too (it was a RuntimeError), telling callers to retry a broken model.
        REQUESTS.labels(outcome="overload").inc()
        return JSONResponse({"error": str(exc)}, status_code=429)
    except Exception as exc:
        REQUESTS.labels(outcome="error").inc()
        return JSONResponse({"error": f"embed failed: {exc}"}, status_code=502)
    REQUESTS.labels(outcome="ok").inc()
    meta["wall_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return {
        "id": engine.provider.id,
        "dim": engine.provider.dim,
        "model": MODEL,
        "vectors": [[float(x) for x in v] for v in vecs],
        "meta": meta,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8100)
    args = parser.parse_args()
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
