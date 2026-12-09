"""Rate limiter and admin sessions against a real Redis."""

import uuid

import pytest

from gateway.metrics import GatewayMetrics
from gateway.ratelimit import RateLimiter, RedisLimiter
from gateway.sessions import SessionStore
from tests.conftest import make_settings, make_tenant
from tests.redis_util import REDIS_URL, requires_redis


@pytest.fixture
async def redis_client():
    from redis.asyncio import Redis

    client = Redis.from_url(REDIS_URL)
    yield client
    await client.aclose()


@requires_redis
async def test_redis_limiter_request_burst_is_shared_across_instances(redis_client):
    prefix = f"test:rl:{uuid.uuid4().hex}"
    tenant = make_tenant(tenant="t1", rpm=60, request_burst=3, tpm=10**9, token_burst=10**9)
    a = RedisLimiter(redis_client, prefix)
    b = RedisLimiter(redis_client, prefix)  # a second gateway replica
    results = [await (a if i % 2 else b).check(tenant, 1) for i in range(4)]
    assert [r.allowed for r in results] == [True, True, True, False]
    assert results[-1].dimension == "requests"
    assert results[-1].retry_after_s > 0


@requires_redis
async def test_redis_limiter_token_dimension_and_settle(redis_client):
    prefix = f"test:rl:{uuid.uuid4().hex}"
    tenant = make_tenant(tenant="t2", rpm=10**6, request_burst=10**6, tpm=600, token_burst=100)
    lim = RedisLimiter(redis_client, prefix)
    assert (await lim.check(tenant, 60)).allowed
    await lim.settle(tenant, 50)  # completion tokens drain the same bucket
    denied = await lim.check(tenant, 60)
    assert not denied.allowed
    assert denied.dimension == "tokens"


@requires_redis
async def test_rate_limiter_uses_redis_and_counts_rejections(redis_client):
    settings = make_settings(ratelimit_key_prefix=f"test:rl:{uuid.uuid4().hex}")
    limiter = RateLimiter(settings, GatewayMetrics(True), redis_client)
    tenant = make_tenant(tenant="t3", rpm=60, request_burst=1)
    assert (await limiter.check(tenant, 1)).allowed
    assert not (await limiter.check(tenant, 1)).allowed


@requires_redis
async def test_sessions_in_redis_are_visible_to_other_replicas(redis_client):
    a, b = SessionStore(redis_client, ttl_s=60), SessionStore(redis_client, ttl_s=60)
    sid = await a.create()
    assert await b.valid(sid)
    await b.revoke(sid)
    assert not await a.valid(sid)


class BrokenRedis:
    async def setex(self, *a):
        raise ConnectionError("down")

    async def exists(self, *a):
        raise ConnectionError("down")

    async def delete(self, *a):
        raise ConnectionError("down")


async def test_sessions_fall_back_to_memory_when_redis_is_down():
    store = SessionStore(BrokenRedis(), ttl_s=60)
    sid = await store.create()
    assert await store.valid(sid)
    await store.revoke(sid)
    assert not await store.valid(sid)


async def test_sessions_memory_expiry_and_garbage():
    store = SessionStore(None, ttl_s=-1)
    sid = await store.create()
    assert not await store.valid(sid)  # already expired
    assert not await store.valid("")
    assert not await store.valid("x" * 500)
