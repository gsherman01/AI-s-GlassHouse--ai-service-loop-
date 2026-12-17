import time


class TokenBucket:
    """A token-bucket rate limiter with continuous refill."""

    def __init__(self, capacity: float, rate: float, clock=None):
        raise NotImplementedError

    def allow(self, cost: float = 1.0) -> bool:
        """Spend cost tokens if available and report whether it succeeded."""
        raise NotImplementedError

    def available(self) -> float:
        """Return the number of tokens available right now."""
        raise NotImplementedError
