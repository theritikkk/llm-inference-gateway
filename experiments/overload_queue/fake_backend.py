"""Fake OpenAI-compatible streaming backend with a hard slot limit.

Why not bench/mock_upstream.py: that mock queues internally for up to 120 s
when it is full, so it would hide the gateway's own queue. This one never
queues: it has `--slots` slots and answers 503 the moment they are all busy,
so every wait we measure happens in the gateway.

Each request streams `--tokens` tokens, the first after `--ttft` seconds and
then one every `--interval` seconds (defaults: 0.1 s + 99 x 0.1 s = 10 s).
When the caller disconnects, Starlette cancels the generator and the request
stops at once: no more tokens are produced for it.

Every request is logged as one JSON line to `--log` with the request id the
load generator put in the prompt (`rid=<id>`), so backend work can be joined
to what the client saw:
  {"rid", "t_start", "t_end", "tokens", "outcome": completed|cancelled}
plus a line per refusal: {"rid", "t", "outcome": "rejected"}. Times are
time.time() (wall clock, shared with the load generator on the same machine).

    python experiments/overload_queue/fake_backend.py --port 9200 --log out.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

RID = re.compile(r"rid=([A-Za-z0-9_-]+)")


def build_app(slots: int, tokens: int, ttft: float, interval: float, log: Path) -> FastAPI:
    app = FastAPI()
    state = {
        "active": 0,
        "max_active": 0,
        "started": 0,
        "completed": 0,
        "cancelled": 0,
        "rejected": 0,
        "tokens": 0,
    }
    fh = log.open("a", buffering=1)

    def write(rec: dict) -> None:
        fh.write(json.dumps(rec) + "\n")

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/stats")
    async def stats():
        return dict(state, slots=slots, t=time.time())

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        text = " ".join(
            str(m.get("content", "")) for m in body.get("messages", []) if isinstance(m, dict)
        )
        m = RID.search(text)
        rid = m.group(1) if m else None
        if state["active"] >= slots:
            state["rejected"] += 1
            write({"rid": rid, "t": time.time(), "outcome": "rejected"})
            return JSONResponse({"error": {"message": "all slots busy"}}, status_code=503)
        # Take the slot synchronously (no await in between), so the limit is exact.
        state["active"] += 1
        state["started"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        t_start = time.time()
        model = body.get("model", "fake")
        cid = f"chatcmpl-{rid or state['started']}"

        def chunk(delta: dict, finish: str | None = None) -> str:
            return (
                "data: "
                + json.dumps(
                    {
                        "id": cid,
                        "object": "chat.completion.chunk",
                        "created": int(t_start),
                        "model": model,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                    }
                )
                + "\n\n"
            )

        async def gen():
            emitted = 0
            outcome = "cancelled"
            try:
                await asyncio.sleep(ttft)
                for i in range(tokens):
                    if i:
                        await asyncio.sleep(interval)
                    yield chunk({"content": f"t{i} "})
                    emitted += 1
                    state["tokens"] += 1
                yield chunk({}, "stop")
                yield (
                    "data: "
                    + json.dumps(
                        {
                            "id": cid,
                            "object": "chat.completion.chunk",
                            "choices": [],
                            "usage": {
                                "prompt_tokens": max(1, len(text) // 4),
                                "completion_tokens": emitted,
                                "total_tokens": max(1, len(text) // 4) + emitted,
                            },
                        }
                    )
                    + "\n\n"
                )
                yield "data: [DONE]\n\n"
                outcome = "completed"
            finally:
                state["active"] -= 1
                state[outcome] += 1
                write(
                    {
                        "rid": rid,
                        "t_start": t_start,
                        "t_end": time.time(),
                        "tokens": emitted,
                        "outcome": outcome,
                    }
                )

        return StreamingResponse(gen(), media_type="text/event-stream")

    return app


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=9200)
    p.add_argument("--slots", type=int, default=100)
    p.add_argument("--tokens", type=int, default=100)
    p.add_argument("--ttft", type=float, default=0.1)
    p.add_argument("--interval", type=float, default=0.1)
    p.add_argument("--log", type=Path, required=True)
    a = p.parse_args()
    app = build_app(a.slots, a.tokens, a.ttft, a.interval, a.log)
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning", backlog=4096)


if __name__ == "__main__":
    main()
