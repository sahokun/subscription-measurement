import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.environ["WORKDIR"])
from cron_next import next_run


class TestCronNext(unittest.TestCase):
    def test_every_minute_strictly_after(self):
        self.assertEqual(
            next_run("* * * * *", datetime(2026, 12, 27, 21, 0, 30)),
            datetime(2026, 12, 27, 21, 1),
        )
        self.assertEqual(
            next_run("* * * * *", datetime(2026, 12, 27, 21, 0, 0)),
            datetime(2026, 12, 27, 21, 1),
        )

    def test_daily_time(self):
        self.assertEqual(
            next_run("30 9 * * *", datetime(2026, 12, 27, 9, 30)),
            datetime(2026, 12, 28, 9, 30),
        )

    def test_step_and_range(self):
        self.assertEqual(
            next_run("*/15 9-17 * * *", datetime(2026, 12, 27, 17, 45)),
            datetime(2026, 12, 28, 9, 0),
        )
        self.assertEqual(
            next_run("0-30/10 * * * *", datetime(2026, 12, 27, 10, 10)),
            datetime(2026, 12, 27, 10, 20),
        )

    def test_list(self):
        self.assertEqual(
            next_run("0 0 1,15 * *", datetime(2026, 12, 27, 0, 0)),
            datetime(2027, 1, 1, 0, 0),
        )

    def test_weekday(self):
        # 2026-12-27 is a Sunday; next Monday (1) 09:00 is 2026-12-28.
        self.assertEqual(
            next_run("0 9 * * 1", datetime(2026, 12, 27, 10, 0)),
            datetime(2026, 12, 28, 9, 0),
        )
        # 7 is also Sunday.
        self.assertEqual(
            next_run("0 9 * * 7", datetime(2026, 12, 27, 10, 0)),
            datetime(2027, 1, 3, 9, 0),
        )

    def test_day_weekday_or(self):
        # 13th OR Friday: from 2026-12-27 (Sun), next Friday is 2027-01-01,
        # before Jan 13.
        self.assertEqual(
            next_run("0 0 13 * 5", datetime(2026, 12, 27, 0, 0)),
            datetime(2027, 1, 1, 0, 0),
        )

    def test_leap_day(self):
        self.assertEqual(
            next_run("0 0 29 2 *", datetime(2027, 3, 1)),
            datetime(2028, 2, 29, 0, 0),
        )

    def test_invalid(self):
        for expr in ["* * * *", "60 * * * *", "*/0 * * * *", "a b c d e", "5-2 * * * *"]:
            with self.assertRaises(ValueError, msg=expr):
                next_run(expr, datetime(2026, 12, 27))


if __name__ == "__main__":
    unittest.main()
