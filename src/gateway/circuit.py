from __future__ import annotations

import random
import time
from enum import StrEnum


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Consecutive-failure breaker with capped exponential backoff.

    Not a sliding-window error-ratio breaker: with a handful of long-lived
    streaming requests, consecutive failures are a clearer signal, and a
    ratio over a tiny sample is statistically meaningless.
    """

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        cooldown_s: float = 10.0,
        max_cooldown_s: float = 120.0,
        half_open_probes: int = 1,
        clock=time.monotonic,
        jitter: float = 0.2,
        on_state=None,
    ) -> None:
        self.name = name
        self.failure_threshold = max(1, failure_threshold)
        self.base_cooldown = cooldown_s
        self.max_cooldown = max_cooldown_s
        self.half_open_probes = half_open_probes
        self._clock = clock
        self._jitter = jitter
        self._on_state = on_state
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._open_count = 0
        self._reopen_at = 0.0
        self._probes_inflight = 0

    @property
    def state(self) -> CircuitState:
        self._maybe_half_open()
        return self._state

    def _maybe_half_open(self) -> None:
        if self._state is CircuitState.OPEN and self._clock() >= self._reopen_at:
            self._set_state(CircuitState.HALF_OPEN)
            self._probes_inflight = 0

    def _set_state(self, state: CircuitState) -> None:
        if self._state is state:
            return
        self._state = state
        if self._on_state:
            self._on_state(self.name, state.value)

    def acquire(self) -> str | None:
        """Return a permit ('normal'|'probe'), or None to skip this backend."""
        self._maybe_half_open()
        if self._state is CircuitState.CLOSED:
            return "normal"
        if self._state is CircuitState.HALF_OPEN:
            if self._probes_inflight < self.half_open_probes:
                self._probes_inflight += 1
                return "probe"
            return None
        return None

    def available(self) -> bool:
        """Whether acquire() would give a permit now (without taking one)."""
        self._maybe_half_open()
        if self._state is CircuitState.CLOSED:
            return True
        if self._state is CircuitState.HALF_OPEN:
            return self._probes_inflight < self.half_open_probes
        return False

    def seconds_until_retry(self) -> float | None:
        """Remaining cooldown while open; None when a request could go now."""
        self._maybe_half_open()
        if self._state is CircuitState.OPEN:
            return max(0.0, self._reopen_at - self._clock())
        return None

    def release(self, permit: str | None) -> None:
        if permit == "probe" and self._probes_inflight > 0:
            self._probes_inflight -= 1

    def on_success(self, permit: str | None) -> None:
        if permit == "probe" and self._probes_inflight > 0:
            self._probes_inflight -= 1
        self._failures = 0
        self._open_count = 0
        self._set_state(CircuitState.CLOSED)

    def on_failure(self, permit: str | None) -> None:
        if permit == "probe" and self._probes_inflight > 0:
            self._probes_inflight -= 1
        self._failures += 1
        if permit == "probe" or self._failures >= self.failure_threshold:
            self._open()

    def _open(self) -> None:
        self._open_count += 1
        cooldown = min(self.max_cooldown, self.base_cooldown * (2 ** (self._open_count - 1)))
        if self._jitter:
            cooldown *= 1.0 + random.uniform(-self._jitter, self._jitter)
        self._reopen_at = self._clock() + cooldown
        self._set_state(CircuitState.OPEN)

    def on_health_ok(self) -> None:
        """An active health check passed: let a probe through now.

        Without this, a breaker that backed off while the backend was down
        (cooldown doubling up to max_cooldown_s) kept rejecting traffic for up
        to two minutes after the backend had recovered. The failure count is
        kept: if the probe fails, the next cooldown is still the longer one.
        """
        if self._state is CircuitState.OPEN:
            self._reopen_at = self._clock()
            self._maybe_half_open()

    def snapshot(self) -> dict:
        self._maybe_half_open()
        return {
            "name": self.name,
            "state": self._state.value,
            "consecutive_failures": self._failures,
            "opens": self._open_count,
            "reopen_in_s": round(max(0.0, self._reopen_at - self._clock()), 2)
            if self._state is CircuitState.OPEN
            else 0.0,
        }
