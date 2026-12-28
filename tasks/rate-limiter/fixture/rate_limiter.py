"""Token bucket rate limiter."""


class TokenBucket:
    """A token bucket that starts full and refills over time."""

    def __init__(self, capacity, refill_per_second, now=0.0):
        raise NotImplementedError

    def allow(self, now, cost=1.0):
        raise NotImplementedError

    def available(self, now):
        raise NotImplementedError
