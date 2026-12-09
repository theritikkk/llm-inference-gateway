"""Gateway with in-process fakes, for API fuzzing (phase 1).

The real FastAPI app and pipeline, with a MemoryStore, a scripted embedder and
a scripted upstream in place of Redis, FastEmbed and model servers. Any 5xx the
fuzzer finds is therefore the gateway's own, not a dependency's.

    python -m bench.paper.fuzz_server --port 8090
"""

from __future__ import annotations

import argparse
from contextlib import asynccontextmanager

import uvicorn

from gateway.cache import MemoryStore
from gateway.main import create_app
from tests.conftest import ScriptedBackend, ScriptedEmbedder, make_settings

API_KEY = "sk-test"
ADMIN_TOKEN = "test-admin"


def build_app():
    settings = make_settings(log_level="ERROR")
    app = create_app(
        settings,
        store_override=MemoryStore(5000, 3600),
        embedder_override=ScriptedEmbedder({}),
        redis_override=None,
        start_health_loop=False,
    )
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        async with original(a) as state:
            a.state.pipeline.router = ScriptedBackend(["fuzzed answer from the scripted upstream"])
            yield state

    app.router.lifespan_context = lifespan
    return app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8090)
    args = ap.parse_args()
    uvicorn.run(build_app(), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
