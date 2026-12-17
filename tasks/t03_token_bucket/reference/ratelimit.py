import time


class TokenBucket:
    """A token-bucket rate limiter with continuous refill."""

    def __init__(self, capacity: float, rate: float, clock=None):
        if capacity <= 0 or rate < 0:
            raise ValueError("capacity must be > 0 and rate >= 0")
        self.capacity = float(capacity)
        self.rate = float(rate)
        self._clock = clock or time.monotonic
        self._tokens = self.capacity
        self._last = self._clock()

    def _refill(self):
        now = self._clock()
        self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
        self._last = now

    def allow(self, cost: float = 1.0) -> bool:
        """Spend cost tokens if available and report whether it succeeded."""
        if cost <= 0 or cost > self.capacity:
            raise ValueError("cost must be in (0, capacity]")
        self._refill()
        if self._tokens >= cost:
            self._tokens -= cost
            return True
        return False

    def available(self) -> float:
        """Return the number of tokens available right now."""
        self._refill()
        return self._tokens
