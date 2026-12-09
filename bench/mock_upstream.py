"""Chaos-injectable OpenAI- and Ollama-compatible model backend.

Used for the load test on machines without a hosted API key. It models the
things that actually matter for a gateway benchmark: queueing at a concurrency
limit, TTFT, per-token pacing, mid-stream stalls, truncation, and hard errors.

Run:
    python bench/mock_upstream.py --port 9101 --name local --ttft-ms 120 \
        --tokens-per-sec 55 --max-concurrency 2
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import random
import time
from dataclasses import asdict, dataclass, field

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

SENTENCES = [
    "The short answer is that it depends on the workload and the SLO you are defending.",
    "Start with the simplest design that meets the target, then measure it under realistic concurrency.",
    "The failure mode matters more than the happy path, so bound the queue and make retries explicit.",
    "A useful rule is to keep the hot path small, observable, and easy to reason about at three in the morning.",
    "Cache the expensive result only when you can explain precisely why a near match is still correct.",
    "When the upstream stalls after headers are sent, the only honest signal left is an in-band error event.",
    "Backpressure is cheaper than a queue that grows until the process runs out of memory.",
    "Measure p50 and p95 separately, because the tail is where the user experience actually breaks.",
    "The tradeoff is usually latency against correctness, and the default should favor correctness.",
    "Write down the invariant, then let the implementation and the tests defend it.",
]


@dataclass
class Chaos:
    ttft_ms: float = 120.0
    ttft_jitter_ms: float = 40.0
    tokens_per_sec: float = 55.0
    max_concurrency: int = 4
    token_count: int = 48
    http_error_rate: float = 0.0
    stall_after_tokens: int | None = None
    stall_seconds: float = 30.0
    truncate_after_tokens: int | None = None
    down: bool = False
    name: str = "mock"
    seed: int = 7


@dataclass
class Stats:
    started: int = 0
    completed: int = 0
    tokens: int = 0
    rejected: int = 0
    active: int = 0
    max_active: int = 0
    queue_wait_ms: list[float] = field(default_factory=list)

    def observe_wait(self, ms: float) -> None:
        self.queue_wait_ms.append(round(ms, 2))
        if len(self.queue_wait_ms) > 2000:
            del self.queue_wait_ms[:1000]


def user_prompt(messages: list[dict]) -> str:
    """The last user turn, without system/developer text.

    The benchmark sends a per-run system tag to isolate the gateway cache
    namespace. Hashing that tag into the mock answer would make the same user
    prompt return different text in each arm, so the response depends only on
    the user turn. Usage still counts the full prompt.
    """
    for message in reversed(messages):
        if message.get("role") == "user" and isinstance(message.get("content"), str):
            return message["content"]
    return " ".join(
        str(m.get("content", "")) for m in messages if isinstance(m.get("content"), str)
    )


def build_app(chaos: Chaos) -> FastAPI:
    app = FastAPI(title=f"mock-upstream-{chaos.name}")
    state = {"chaos": chaos, "stats": Stats(), "sem": asyncio.Semaphore(chaos.max_concurrency)}
    rng = random.Random(chaos.seed)

    def response_text(prompt: str, count: int) -> list[str]:
        h = int(hashlib.sha256(prompt.encode()).hexdigest()[:8], 16)
        topic = " ".join(prompt.split()[:8]).strip(" .,:;?!")
        words = (
            f"On {topic or 'this question'}: "
            + " ".join(SENTENCES[(h + i) % len(SENTENCES)] for i in range(4))
        ).split()
        return words[:count] if count else words

    def usage(prompt_text: str, completion: int) -> dict:
        p = max(1, (len(prompt_text) + 3) // 4)
        return {"prompt_tokens": p, "completion_tokens": completion, "total_tokens": p + completion}

    @app.get("/health")
    async def health():
        return {"ok": not state["chaos"].down, "name": state["chaos"].name}

    @app.get("/v1/models")
    async def models():
        return {
            "object": "list",
            "data": [{"id": f"mock-{state['chaos'].name}", "object": "model"}],
        }

    @app.get("/api/tags")
    async def tags():
        return {"models": [{"name": f"mock-{state['chaos'].name}"}]}

    @app.get("/admin/config")
    async def get_config():
        return {"chaos": asdict(state["chaos"]), "stats": asdict(state["stats"])}

    @app.post("/admin/config")
    async def set_config(request: Request):
        payload = await request.json()
        c: Chaos = state["chaos"]
        for key, value in payload.items():
            if not hasattr(c, key):
                return JSONResponse({"error": f"unknown field {key}"}, status_code=400)
            setattr(c, key, value)
        state["sem"] = asyncio.Semaphore(max(1, int(c.max_concurrency)))
        return {"ok": True, "chaos": asdict(c)}

    @app.post("/admin/reset")
    async def reset():
        state["stats"] = Stats()
        return {"ok": True}

    @app.get("/admin/stats")
    async def stats():
        s: Stats = state["stats"]
        waits = sorted(s.queue_wait_ms)

        def pct(p):
            return waits[min(len(waits) - 1, math.ceil(p / 100 * len(waits)))] if waits else 0.0

        return {
            "started": s.started,
            "completed": s.completed,
            "tokens": s.tokens,
            "rejected": s.rejected,
            "active": s.active,
            "max_active": s.max_active,
            "queue_p50_ms": pct(50),
            "queue_p95_ms": pct(95),
        }

    def chunk(
        completion_id: str, model: str, created: int, delta: dict, finish=None, usage_obj=None
    ):
        payload = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        if usage_obj:
            payload["usage"] = usage_obj
        return f"data: {json.dumps(payload)}\n\n"

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        c: Chaos = state["chaos"]
        s: Stats = state["stats"]
        if c.down:
            s.rejected += 1
            return JSONResponse(
                {"error": {"message": "backend is down", "type": "server_error"}}, status_code=503
            )
        if c.http_error_rate and rng.random() < c.http_error_rate:
            s.rejected += 1
            return JSONResponse(
                {"error": {"message": "injected 503", "type": "server_error"}}, status_code=503
            )
        prompt = " ".join(
            str(m.get("content", ""))
            for m in body.get("messages", [])
            if isinstance(m.get("content"), str)
        )
        model = body.get("model", f"mock-{c.name}")
        count = int(body.get("max_tokens") or c.token_count)
        words = response_text(user_prompt(body.get("messages", [])), min(count, c.token_count))
        include_usage = bool((body.get("stream_options") or {}).get("include_usage"))
        completion_id = "chatcmpl-" + hashlib.sha256(f"{time.time_ns()}".encode()).hexdigest()[:16]
        created = int(time.time())
        s.started += 1
        sem = state["sem"]
        started = time.perf_counter()
        try:
            await asyncio.wait_for(sem.acquire(), timeout=120)
        except TimeoutError:
            s.rejected += 1
            return JSONResponse({"error": {"message": "queue timeout"}}, status_code=503)
        wait_ms = (time.perf_counter() - started) * 1000
        s.observe_wait(wait_ms)
        s.active += 1
        s.max_active = max(s.max_active, s.active)
        prompt_tokens = max(1, (len(prompt) + 3) // 4)

        async def gen():
            emitted = 0
            try:
                delay = max(0.0, c.ttft_ms + rng.uniform(-c.ttft_jitter_ms, c.ttft_jitter_ms))
                await asyncio.sleep(delay / 1000)
                for word in words:
                    if c.stall_after_tokens is not None and emitted >= c.stall_after_tokens:
                        await asyncio.sleep(c.stall_seconds)
                    if c.truncate_after_tokens is not None and emitted >= c.truncate_after_tokens:
                        return
                    yield chunk(completion_id, model, created, {"content": word + " "})
                    emitted += 1
                    s.tokens += 1
                    pause = 1.0 / max(1.0, c.tokens_per_sec) * rng.uniform(0.75, 1.25)
                    await asyncio.sleep(pause)
                yield chunk(completion_id, model, created, {}, "stop")
                if include_usage:
                    usage_obj = usage(prompt, emitted)
                    yield (
                        "data: "
                        + json.dumps(
                            {
                                "id": completion_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model,
                                "choices": [],
                                "usage": usage_obj,
                            }
                        )
                        + "\n\n"
                    )
                yield "data: [DONE]\n\n"
                s.completed += 1
            finally:
                s.active -= 1
                sem.release()

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.post("/api/chat")
    async def ollama_chat(request: Request):
        body = await request.json()
        c: Chaos = state["chaos"]
        s: Stats = state["stats"]
        if c.down:
            s.rejected += 1
            return JSONResponse({"error": "backend is down"}, status_code=503)
        if c.http_error_rate and rng.random() < c.http_error_rate:
            s.rejected += 1
            return JSONResponse({"error": "injected 503"}, status_code=503)
        prompt = " ".join(
            str(m.get("content", ""))
            for m in body.get("messages", [])
            if isinstance(m.get("content"), str)
        )
        model = body.get("model", f"mock-{c.name}")
        options = body.get("options") or {}
        count = int(options.get("num_predict") or c.token_count)
        words = response_text(user_prompt(body.get("messages", [])), min(count, c.token_count))
        s.started += 1
        sem = state["sem"]
        started = time.perf_counter()
        try:
            await asyncio.wait_for(sem.acquire(), timeout=120)
        except TimeoutError:
            s.rejected += 1
            return JSONResponse({"error": "queue timeout"}, status_code=503)
        s.observe_wait((time.perf_counter() - started) * 1000)
        s.active += 1
        s.max_active = max(s.max_active, s.active)
        prompt_tokens = max(1, (len(prompt) + 3) // 4)

        async def gen():
            emitted = 0
            try:
                delay = max(0.0, c.ttft_ms + rng.uniform(-c.ttft_jitter_ms, c.ttft_jitter_ms))
                await asyncio.sleep(delay / 1000)
                for word in words:
                    if c.stall_after_tokens is not None and emitted >= c.stall_after_tokens:
                        await asyncio.sleep(c.stall_seconds)
                    if c.truncate_after_tokens is not None and emitted >= c.truncate_after_tokens:
                        return
                    line = {
                        "model": model,
                        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "message": {"role": "assistant", "content": word + " "},
                        "done": False,
                    }
                    yield json.dumps(line) + "\n"
                    emitted += 1
                    s.tokens += 1
                    await asyncio.sleep(1.0 / max(1.0, c.tokens_per_sec) * rng.uniform(0.75, 1.25))
                yield (
                    json.dumps(
                        {
                            "model": model,
                            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "message": {"role": "assistant", "content": ""},
                            "done": True,
                            "done_reason": "stop",
                            "prompt_eval_count": prompt_tokens,
                            "eval_count": emitted,
                        }
                    )
                    + "\n"
                )
                s.completed += 1
            finally:
                s.active -= 1
                sem.release()

        return StreamingResponse(gen(), media_type="application/x-ndjson")

    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.environ.get("MOCK_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MOCK_PORT", "9101")))
    parser.add_argument("--name", default=os.environ.get("MOCK_NAME", "local"))
    parser.add_argument(
        "--ttft-ms", type=float, default=float(os.environ.get("MOCK_TTFT_MS", "120"))
    )
    parser.add_argument(
        "--ttft-jitter-ms", type=float, default=float(os.environ.get("MOCK_TTFT_JITTER_MS", "40"))
    )
    parser.add_argument(
        "--tokens-per-sec", type=float, default=float(os.environ.get("MOCK_TPS", "55"))
    )
    parser.add_argument(
        "--max-concurrency", type=int, default=int(os.environ.get("MOCK_MAX_CONCURRENCY", "4"))
    )
    parser.add_argument(
        "--token-count", type=int, default=int(os.environ.get("MOCK_TOKEN_COUNT", "48"))
    )
    parser.add_argument("--stall-after-tokens", type=int, default=None)
    parser.add_argument("--stall-seconds", type=float, default=30)
    args = parser.parse_args()
    chaos = Chaos(
        name=args.name,
        ttft_ms=args.ttft_ms,
        ttft_jitter_ms=args.ttft_jitter_ms,
        tokens_per_sec=args.tokens_per_sec,
        max_concurrency=args.max_concurrency,
        token_count=args.token_count,
        stall_after_tokens=args.stall_after_tokens,
        stall_seconds=args.stall_seconds,
    )
    app = build_app(chaos)
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
