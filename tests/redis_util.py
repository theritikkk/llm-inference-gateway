"""Shared helper: Redis-backed tests run when Redis listens on 6390 (CI starts one)."""

import os
import socket

import pytest

REDIS_URL = os.environ.get("GATEWAY_TEST_REDIS_URL", "redis://127.0.0.1:6390/0")


def redis_available() -> bool:
    try:
        socket.create_connection(("127.0.0.1", 6390), timeout=0.3).close()
        return True
    except OSError:
        return False


requires_redis = pytest.mark.skipif(not redis_available(), reason="redis not running on 6390")
