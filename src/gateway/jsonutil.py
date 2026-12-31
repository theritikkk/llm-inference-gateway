"""Compact JSON to and from bytes: orjson when it is installed, else the standard library.

orjson is optional (`pip install 'llm-inference-gateway[fast-json]'`). Every
orjson release up to 3.13.0 is affected by PYSEC-2026-4403..4406 (heap
overflows in dumps, a use-after-free and key substitution in loads) and no
fixed release exists yet, so the default install does not include it and the
standard library is used. Installing orjson makes streaming and cache entries
cheaper (about 2 µs saved per streamed chunk); GATEWAY_JSON=stdlib turns it
off without uninstalling it.

Both write the same compact form (no spaces, non-ASCII kept as UTF-8), and
`loads` reads what either wrote, so instances with and without orjson can share
one Redis. Text that feeds a cache key or a token estimate goes through
`dumps_stable`, which always uses the standard library: the two libraries can
spell some numbers differently (orjson writes 1e16, json 1e+16), and a cache
key must not depend on which one is installed.
"""

from __future__ import annotations

import importlib
import json
import os
from types import ModuleType
from typing import Any

_orjson: ModuleType | None
try:
    _orjson = importlib.import_module("orjson")
except ImportError:  # the default install
    _orjson = None

if os.environ.get("GATEWAY_JSON", "").strip().lower() == "stdlib":
    _orjson = None

BACKEND = "orjson" if _orjson is not None else "stdlib"


def dumps_stable(obj: Any, *, sort_keys: bool = False) -> bytes:
    """The same bytes whatever is installed: for cache keys and estimates."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys).encode()


def dumps(obj: Any) -> bytes:
    if _orjson is not None:
        out: bytes = _orjson.dumps(obj)
        return out
    return dumps_stable(obj)


def loads(data: bytes | str) -> Any:
    if _orjson is not None:
        return _orjson.loads(data)
    return json.loads(data)
