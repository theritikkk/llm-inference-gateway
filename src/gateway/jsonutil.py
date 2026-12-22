"""Compact JSON to and from bytes, on the standard library.

The gateway used orjson. Every orjson release up to 3.13.0 (the latest at the
time of writing) is affected by PYSEC-2026-4403..4406 (heap overflows in
dumps, a use-after-free and key substitution in loads) and no fixed release
exists, so it was replaced. The output is the same compact form orjson writes
(no spaces, non-ASCII kept as UTF-8).
"""

from __future__ import annotations

import json
from typing import Any


def dumps(obj: Any, *, sort_keys: bool = False) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys).encode()


def loads(data: bytes | str) -> Any:
    return json.loads(data)
