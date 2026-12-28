import os
import sys
import unittest

sys.path.insert(0, os.environ["WORKDIR"])
from rate_limiter import TokenBucket


class TestTokenBucket(unittest.TestCase):
    def test_starts_full_and_drains(self):
        bucket = TokenBucket(3, 1.0, now=0.0)
        self.assertTrue(bucket.allow(0.0))
        self.assertTrue(bucket.allow(0.0))
        self.assertTrue(bucket.allow(0.0))
        self.assertFalse(bucket.allow(0.0))

    def test_refill_and_cap(self):
        bucket = TokenBucket(2, 0.5, now=0.0)
        self.assertTrue(bucket.allow(0.0, cost=2.0))
        self.assertFalse(bucket.allow(1.0))  # only 0.5 refilled
        self.assertTrue(bucket.allow(2.0))   # 1.0 available
        self.assertAlmostEqual(bucket.available(100.0), 2.0)  # capped

    def test_cost_above_capacity(self):
        bucket = TokenBucket(2, 1.0, now=0.0)
        self.assertFalse(bucket.allow(0.0, cost=3.0))
        self.assertAlmostEqual(bucket.available(0.0), 2.0)

    def test_available_does_not_mutate(self):
        bucket = TokenBucket(5, 1.0, now=0.0)
        self.assertTrue(bucket.allow(0.0, cost=5.0))
        self.assertAlmostEqual(bucket.available(3.0), 3.0)
        self.assertAlmostEqual(bucket.available(3.0), 3.0)
        self.assertTrue(bucket.allow(3.0, cost=3.0))
        self.assertFalse(bucket.allow(3.0))

    def test_clock_rollback(self):
        bucket = TokenBucket(5, 1.0, now=10.0)
        self.assertTrue(bucket.allow(10.0, cost=5.0))
        self.assertFalse(bucket.allow(5.0))    # rollback: no refill
        self.assertFalse(bucket.allow(10.5))   # only 0.5 since t=10
        self.assertTrue(bucket.allow(11.0))    # 1.0 since t=10

    def test_invalid_args(self):
        with self.assertRaises(ValueError):
            TokenBucket(0, 1.0)
        with self.assertRaises(ValueError):
            TokenBucket(1, 0)
        bucket = TokenBucket(1, 1.0)
        with self.assertRaises(ValueError):
            bucket.allow(0.0, cost=0)


if __name__ == "__main__":
    unittest.main()
