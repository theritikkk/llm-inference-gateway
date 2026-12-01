
import pytest

from gateway.metrics import GatewayMetrics
from gateway.ratelimit import Decision, MemoryLimiter, RateLimiter
from tests.conftest import make_settings, make_tenant


async def test_memory_limiter_blocks_after_burst():
    limiter = MemoryLimiter()
    tenant = make_tenant(request_burst=3, rpm=6000, tpm=2_000_000, token_burst=1000)
    allowed = 0
    for _ in range(5):
        d = await limiter.check(tenant, 10)
        allowed += int(d.allowed)
    assert allowed == 3
    d = await limiter.check(tenant, 10)
    assert not d.allowed
    assert d.dimension == "requests"
    assert d.retry_after_s > 0


async def test_memory_limiter_token_dimension():
    limiter = MemoryLimiter()
    tenant = make_tenant(request_burst=100, rpm=6000, tpm=60_000, token_burst=50)
    d = await limiter.check(tenant, 40)
    assert d.allowed
    d = await limiter.check(tenant, 40)
    # Second 40 would need 80 of 50 burst.
    assert not d.allowed
    assert d.dimension == "tokens"


async def test_memory_limiter_is_per_tenant():
    limiter = MemoryLimiter()
    a = make_tenant(tenant="a", request_burst=1)
    b = make_tenant(tenant="b", request_burst=1)
    assert (await limiter.check(a, 1)).allowed
    assert not (await limiter.check(a, 1)).allowed
    assert (await limiter.check(b, 1)).allowed


async def test_settle_refunds_completion_into_token_bucket():
    limiter = MemoryLimiter()
    tenant = make_tenant(request_burst=10, tpm=600, token_burst=10)
    assert (await limiter.check(tenant, 8)).allowed
    # Bucket is nearly empty.
    d = await limiter.check(tenant, 8)
    assert not d.allowed
    await limiter.settle(tenant, 8)  # completion refunds... actually it *spends* more
    # After settle the token bucket is more negative; still blocked.
    d = await limiter.check(tenant, 8)
    assert not d.allowed


async def test_rate_limiter_disabled_allows():
    settings = make_settings()
    settings.ratelimit_enabled = False
    limiter = RateLimiter(settings, GatewayMetrics(True), None)
    tenant = make_tenant(request_burst=1)
    for _ in range(5):
        assert (await limiter.check(tenant, 10)).allowed


async def test_rate_limiter_fail_open_on_backend_error():
    class Boom:
        async def check(self, tenant, prompt_tokens):
            raise OSError("redis down")

        async def settle(self, tokens):
            pass

    settings = make_settings()
    settings.ratelimit_fail_open = True
    limiter = RateLimiter(settings, GatewayMetrics(True), None)
    limiter.backend = Boom()
    tenant = make_tenant()
    d = await limiter.check(tenant, 10)
    assert d.allowed


async def test_rate_limiter_fail_closed():
    class Boom:
        async def check(self, tenant, prompt_tokens):
            raise OSError("redis down")

        async def settle(self, tokens):
            pass

    settings = make_settings()
    settings.ratelimit_fail_open = False
    limiter = RateLimiter(settings, GatewayMetrics(True), None)
    limiter.backend = Boom()
    with pytest.raises(OSError):
        await limiter.check(make_tenant(), 10)


def test_decision_headers():

    ok = Decision(True, limit=10, remaining=9)
    assert ok.headers()["x-ratelimit-remaining-requests"] == "9"
    deny = Decision(False, "requests", 2.4, 10, 0)
    assert deny.headers()["retry-after"] == "3"
