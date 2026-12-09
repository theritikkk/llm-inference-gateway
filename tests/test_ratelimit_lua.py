"""The Redis (Lua) rate limiter: the one every replica shares in production.

These need Redis on 6390 (CI starts one). The fail-open/fail-closed tests point
at a closed port and run everywhere.
"""

from __future__ import annotations

import socket
import uuid

import pytest

from gateway.metrics import GatewayMetrics
from gateway.ratelimit import RateLimiter, RedisLimiter
from tests.conftest import make_settings, make_tenant

REDIS_URL = "redis://127.0.0.1:6390/0"


def _redis_up() -> bool:
    try:
        socket.create_connection(("127.0.0.1", 6390), timeout=0.3).close()
        return True
    except OSError:
        return False


redis_only = pytest.mark.skipif(not _redis_up(), reason="redis not running on 6390")


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
async def redis_client():
    from redis.asyncio import Redis

    client = Redis.from_url(REDIS_URL, socket_timeout=2.0)
    yield client
    await client.aclose()


def _dead_redis():
    """A client for a closed port that fails fast instead of retrying."""
    from redis.asyncio import Redis
    from redis.asyncio.retry import Retry
    from redis.backoff import NoBackoff

    return Redis(
        host="127.0.0.1",
        port=_closed_port(),
        socket_connect_timeout=0.2,
        retry=Retry(NoBackoff(), 0),
    )


def _prefix() -> str:
    return f"test:rl:{uuid.uuid4().hex}"


@redis_only
async def test_redis_limiter_blocks_after_request_burst(redis_client):
    limiter = RedisLimiter(redis_client, _prefix())
    tenant = make_tenant(request_burst=3, rpm=60, tpm=2_000_000, token_burst=1_000_000)
    results = [await limiter.check(tenant, 10) for _ in range(4)]
    assert [d.allowed for d in results] == [True, True, True, False]
    blocked = results[-1]
    assert blocked.dimension == "requests"
    # 1 request/s refill: the next token is under a second away.
    assert 0 < blocked.retry_after_s <= 1.0
    assert blocked.headers()["retry-after"] == "1"


@redis_only
async def test_redis_limiter_token_dimension(redis_client):
    limiter = RedisLimiter(redis_client, _prefix())
    tenant = make_tenant(request_burst=100, rpm=6000, tpm=60_000, token_burst=50)
    assert (await limiter.check(tenant, 40)).allowed
    d = await limiter.check(tenant, 40)
    assert not d.allowed
    assert d.dimension == "tokens"
    assert d.retry_after_s > 0


@redis_only
async def test_redis_limiter_budget_is_shared_across_replicas(redis_client):
    """Two limiter instances (two gateway replicas) draw on one bucket."""
    from redis.asyncio import Redis

    prefix = _prefix()
    other = Redis.from_url(REDIS_URL, socket_timeout=2.0)
    try:
        a = RedisLimiter(redis_client, prefix)
        b = RedisLimiter(other, prefix)
        tenant = make_tenant(request_burst=4, rpm=60)
        allowed = 0
        for i in range(8):
            d = await (a if i % 2 == 0 else b).check(tenant, 1)
            allowed += int(d.allowed)
        assert allowed == 4
    finally:
        await other.aclose()


@redis_only
async def test_redis_limiter_is_per_tenant(redis_client):
    limiter = RedisLimiter(redis_client, _prefix())
    a = make_tenant(tenant="a", request_burst=1, rpm=60)
    b = make_tenant(tenant="b", request_burst=1, rpm=60)
    assert (await limiter.check(a, 1)).allowed
    assert not (await limiter.check(a, 1)).allowed
    assert (await limiter.check(b, 1)).allowed


@redis_only
async def test_redis_limiter_settle_debits_completion_tokens(redis_client):
    limiter = RedisLimiter(redis_client, _prefix())
    tenant = make_tenant(request_burst=100, rpm=6000, tpm=60, token_burst=100)
    assert (await limiter.check(tenant, 10)).allowed  # 90 left
    await limiter.settle(tenant, 85)  # 5 left
    d = await limiter.check(tenant, 10)
    assert not d.allowed
    assert d.dimension == "tokens"
    # Zero / negative completions are a no-op, not a refund.
    await limiter.settle(tenant, 0)
    assert not (await limiter.check(tenant, 10)).allowed


@redis_only
async def test_redis_limiter_keys_expire(redis_client):
    prefix = _prefix()
    limiter = RedisLimiter(redis_client, prefix)
    tenant = make_tenant(tenant="ttl", request_burst=5, rpm=60, tpm=60)
    await limiter.check(tenant, 1)
    req_key, tok_key = limiter._keys("ttl")
    assert 0 < await redis_client.pttl(req_key) <= 60_000
    assert 0 < await redis_client.pttl(tok_key) <= 60_000


@redis_only
async def test_rate_limiter_uses_redis_backend_and_counts_rejections(redis_client):
    settings = make_settings(ratelimit_key_prefix=_prefix())
    metrics = GatewayMetrics(True)
    limiter = RateLimiter(settings, metrics, redis_client)
    assert isinstance(limiter.backend, RedisLimiter)
    tenant = make_tenant(request_burst=1, rpm=60)
    assert (await limiter.check(tenant, 1)).allowed
    assert not (await limiter.check(tenant, 1)).allowed
    assert (
        metrics.ratelimit_rejections.labels(tenant="acme", dimension="requests")._value.get() == 1
    )


async def test_rate_limiter_fails_open_when_redis_is_down():

    dead = _dead_redis()
    metrics = GatewayMetrics(True)
    limiter = RateLimiter(make_settings(), metrics, dead)
    try:
        d = await limiter.check(make_tenant(), 10)
        assert d.allowed
        await limiter.settle(make_tenant(), 10)  # must not raise
        assert metrics.ratelimit_errors._value.get() == 2
    finally:
        await dead.aclose()


async def test_rate_limiter_fails_closed_when_configured():
    from redis.exceptions import RedisError

    dead = _dead_redis()
    limiter = RateLimiter(make_settings(ratelimit_fail_open=False), GatewayMetrics(True), dead)
    try:
        with pytest.raises((RedisError, OSError)):
            await limiter.check(make_tenant(), 10)
    finally:
        await dead.aclose()


async def test_rate_limiter_disabled_skips_backend():

    dead = _dead_redis()
    metrics = GatewayMetrics(True)
    limiter = RateLimiter(make_settings(ratelimit_enabled=False), metrics, dead)
    try:
        assert (await limiter.check(make_tenant(), 10)).allowed
        await limiter.settle(make_tenant(), 10)
        assert metrics.ratelimit_errors._value.get() == 0
    finally:
        await dead.aclose()
