import time

from gateway.circuit import CircuitBreaker, CircuitState


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, s: float) -> None:
        self.now += s


def test_closed_allows_all():
    b = CircuitBreaker("x", clock=time.monotonic)
    assert b.state is CircuitState.CLOSED
    assert b.acquire() == "normal"


def test_opens_after_consecutive_failures():
    b = CircuitBreaker("x", failure_threshold=3, clock=time.monotonic, jitter=0.0)
    p = b.acquire()
    b.on_failure(p)
    assert b.state is CircuitState.CLOSED
    p = b.acquire()
    b.on_failure(p)
    assert b.state is CircuitState.CLOSED
    p = b.acquire()
    b.on_failure(p)
    assert b.state is CircuitState.OPEN
    assert b.acquire() is None


def test_success_resets_failure_count():
    b = CircuitBreaker("x", failure_threshold=3, clock=time.monotonic, jitter=0.0)
    for _ in range(2):
        p = b.acquire()
        b.on_failure(p)
    p = b.acquire()
    b.on_success(p)
    assert b.state is CircuitState.CLOSED
    # Two more failures should not open (count was reset).
    for _ in range(2):
        p = b.acquire()
        b.on_failure(p)
    assert b.state is CircuitState.CLOSED


def test_half_open_after_cooldown_then_probe():
    clock = FakeClock()
    b = CircuitBreaker("x", failure_threshold=1, cooldown_s=10, clock=clock, jitter=0.0)
    p = b.acquire()
    b.on_failure(p)
    assert b.state is CircuitState.OPEN
    clock.advance(11)
    assert b.state is CircuitState.HALF_OPEN
    permit = b.acquire()
    assert permit == "probe"
    # Second probe is blocked while one is inflight.
    assert b.acquire() is None
    b.on_success(permit)
    assert b.state is CircuitState.CLOSED


def test_failed_probe_reopens():
    clock = FakeClock()
    b = CircuitBreaker("x", failure_threshold=1, cooldown_s=10, clock=clock, jitter=0.0)
    p = b.acquire()
    b.on_failure(p)
    assert b.state is CircuitState.OPEN
    clock.advance(11)
    permit = b.acquire()
    assert permit == "probe"
    b.on_failure(permit)
    assert b.state is CircuitState.OPEN


def test_backoff_grows():
    clock = FakeClock()
    b = CircuitBreaker(
        "x", failure_threshold=1, cooldown_s=10, max_cooldown_s=40, clock=clock, jitter=0.0
    )
    for i in range(4):
        # Force open via failure, wait, fail the probe.
        if b.state is CircuitState.OPEN:
            clock.advance(100)
        p = b.acquire()
        b.on_failure(p)
    # open_count should have grown; cooldown capped at 40.
    snap = b.snapshot()
    assert snap["opens"] >= 3


def test_health_ok_lets_a_probe_through_an_open_breaker():
    now = [0.0]
    b = CircuitBreaker("x", failure_threshold=1, cooldown_s=60, jitter=0, clock=lambda: now[0])
    b.on_failure(b.acquire())
    assert b.acquire() is None  # open, 60 s cooldown
    b.on_health_ok()
    permit = b.acquire()
    assert permit == "probe"
    b.on_failure(permit)  # probe fails: back off further, the count is kept
    now[0] = 100.0
    assert b.acquire() is None  # second cooldown is 120 s
    b.on_health_ok()
    assert b.acquire() == "probe"


def test_health_ok_is_a_no_op_when_closed():
    b = CircuitBreaker("x", jitter=0)
    b.on_health_ok()
    assert b.acquire() == "normal"
