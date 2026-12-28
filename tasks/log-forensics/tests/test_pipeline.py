import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.environ["WORKDIR"])
from pipeline import aggregate_lines, aggregate_log

WORKDIR = Path(os.environ["WORKDIR"])


def ev(event_id="evt-1", user_id="u0001", event_type="click", amount_yen=0,
       host="web-1", ts="2026-12-20T03:00:00Z",
       received_at="2026-12-20T03:01:00Z", attempt=1):
    return json.dumps({
        "kind": "event",
        "event_id": event_id,
        "user_id": user_id,
        "event_type": event_type,
        "amount_yen": amount_yen,
        "host": host,
        "ts": ts,
        "received_at": received_at,
        "attempt": attempt,
    })


# Default ts 2026-12-20T03:00:00Z is 12:00 JST on 2026-12-20.
DAY = "2026-12-20"


class TestDedup(unittest.TestCase):
    def test_same_user_same_type_distinct_ids_both_count(self):
        result = aggregate_lines([ev("evt-1"), ev("evt-2"), ev("evt-3")])
        self.assertEqual(result, {f"{DAY}|click": {"count": 3, "amount": 0}})

    def test_retry_same_id_counted_once(self):
        lines = [
            ev("evt-1", event_type="purchase", amount_yen=1000),
            ev("evt-1", event_type="purchase", amount_yen=1000,
               received_at="2026-12-20T03:05:00Z", attempt=2),
            ev("evt-1", event_type="purchase", amount_yen=1000,
               received_at="2026-12-20T03:09:00Z", attempt=3),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {f"{DAY}|purchase": {"count": 1, "amount": 1000}})

    def test_duplicate_id_first_occurrence_wins(self):
        lines = [
            ev("evt-1", event_type="purchase", amount_yen=1000),
            ev("evt-1", event_type="purchase", amount_yen=9999,
               received_at="2026-12-20T04:00:00Z", attempt=2),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {f"{DAY}|purchase": {"count": 1, "amount": 1000}})

    def test_duplicate_id_is_global_across_users_and_types(self):
        lines = [
            ev("evt-1", user_id="u0001", event_type="click"),
            ev("evt-1", user_id="u0002", event_type="signup",
               received_at="2026-12-20T03:02:00Z", attempt=2),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {f"{DAY}|click": {"count": 1, "amount": 0}})

    def test_same_user_repeats_across_types_and_days(self):
        lines = [
            ev("evt-1", event_type="click"),
            ev("evt-2", event_type="click"),
            ev("evt-3", event_type="signup"),
            ev("evt-4", event_type="click", ts="2026-12-21T03:00:00Z",
               received_at="2026-12-21T03:01:00Z"),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {
            f"{DAY}|click": {"count": 2, "amount": 0},
            f"{DAY}|signup": {"count": 1, "amount": 0},
            "2026-12-21|click": {"count": 1, "amount": 0},
        })

    def test_late_duplicate_still_deduplicated(self):
        lines = [
            ev("evt-1", event_type="purchase", amount_yen=500),
            ev("evt-2", ts="2026-12-22T03:00:00Z",
               received_at="2026-12-22T03:01:00Z"),
            ev("evt-1", event_type="purchase", amount_yen=500,
               received_at="2026-12-22T04:00:00Z", attempt=2),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result[f"{DAY}|purchase"], {"count": 1, "amount": 500})
        self.assertEqual(result["2026-12-22|click"], {"count": 1, "amount": 0})


class TestJstBucket(unittest.TestCase):
    def test_just_before_jst_midnight(self):
        # 14:59:59Z = 23:59:59 JST, same calendar day.
        result = aggregate_lines([ev(ts="2026-12-20T14:59:59Z",
                                     received_at="2026-12-20T15:00:30Z")])
        self.assertEqual(list(result), [f"{DAY}|click"])

    def test_exactly_jst_midnight_is_next_day(self):
        # 15:00:00Z = 00:00:00 JST next day.
        result = aggregate_lines([ev(ts="2026-12-20T15:00:00Z",
                                     received_at="2026-12-20T15:01:00Z")])
        self.assertEqual(list(result), ["2026-12-21|click"])

    def test_evening_utc_is_next_jst_day(self):
        result = aggregate_lines([ev(ts="2026-12-19T16:00:00Z",
                                     received_at="2026-12-19T16:01:00Z")])
        self.assertEqual(list(result), [f"{DAY}|click"])

    def test_late_evening_utc_is_next_jst_morning(self):
        result = aggregate_lines([ev(ts="2026-12-19T23:00:00Z",
                                     received_at="2026-12-19T23:01:00Z")])
        self.assertEqual(list(result), [f"{DAY}|click"])

    def test_jst_year_boundary(self):
        result = aggregate_lines([ev(ts="2026-12-31T15:30:00Z",
                                     received_at="2026-12-31T15:31:00Z")])
        self.assertEqual(list(result), ["2027-01-01|click"])

    def test_utc_morning_stays_same_jst_day(self):
        result = aggregate_lines([ev(ts="2026-12-20T00:30:00Z",
                                     received_at="2026-12-20T00:31:00Z")])
        self.assertEqual(list(result), [f"{DAY}|click"])


class TestHostClockSkew(unittest.TestCase):
    # web-3 records timestamps 9 hours ahead of true UTC time
    # (JST wall clock labelled as UTC), so its recorded ts must be
    # shifted back 9 hours before JST bucketing. Equivalently, the
    # JST bucket date is the recorded date.
    def test_web3_evening_recorded_time(self):
        # Recorded 20:00Z -> true 11:00Z -> 20:00 JST same day.
        result = aggregate_lines([ev(host="web-3", ts="2026-12-20T20:00:00Z",
                                     received_at="2026-12-20T11:01:00Z")])
        self.assertEqual(list(result), [f"{DAY}|click"])

    def test_web3_recorded_afternoon(self):
        result = aggregate_lines([ev(host="web-3", ts="2026-12-20T15:00:00Z",
                                     received_at="2026-12-20T06:01:00Z")])
        self.assertEqual(list(result), [f"{DAY}|click"])

    def test_web3_recorded_just_before_1500(self):
        result = aggregate_lines([ev(host="web-3", ts="2026-12-20T14:59:00Z",
                                     received_at="2026-12-20T06:00:00Z")])
        self.assertEqual(list(result), [f"{DAY}|click"])

    def test_web3_recorded_early_morning(self):
        # Recorded 00:30 -> true 15:30Z previous day -> 00:30 JST.
        result = aggregate_lines([ev(host="web-3", ts="2026-12-20T00:30:00Z",
                                     received_at="2026-12-19T15:31:00Z")])
        self.assertEqual(list(result), [f"{DAY}|click"])

    def test_web1_same_timestamp_not_corrected(self):
        # Same recorded ts on a healthy host: 20:00Z = 05:00 JST next day.
        result = aggregate_lines([ev(host="web-1", ts="2026-12-20T20:00:00Z",
                                     received_at="2026-12-20T20:01:00Z")])
        self.assertEqual(list(result), ["2026-12-21|click"])

    def test_web2_same_timestamp_not_corrected(self):
        result = aggregate_lines([ev(host="web-2", ts="2026-12-20T20:00:00Z",
                                     received_at="2026-12-20T20:01:00Z")])
        self.assertEqual(list(result), ["2026-12-21|click"])

    def test_web3_purchase_amount_in_corrected_bucket(self):
        lines = [
            ev("evt-1", host="web-3", event_type="purchase", amount_yen=7000,
               ts="2026-12-20T21:00:00Z", received_at="2026-12-20T12:01:00Z"),
            ev("evt-2", host="web-1", event_type="purchase", amount_yen=3000,
               ts="2026-12-20T12:00:00Z", received_at="2026-12-20T12:01:00Z"),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {f"{DAY}|purchase": {"count": 2, "amount": 10000}})


class TestLateAndOutOfOrder(unittest.TestCase):
    def test_out_of_order_previous_day_counts(self):
        lines = [
            ev("evt-1", ts="2026-12-20T03:00:00Z",
               received_at="2026-12-20T03:01:00Z"),
            ev("evt-2", ts="2026-12-19T03:00:00Z",
               received_at="2026-12-20T03:02:00Z"),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {
            "2026-12-19|click": {"count": 1, "amount": 0},
            f"{DAY}|click": {"count": 1, "amount": 0},
        })

    def test_very_late_received_counts_in_occurrence_bucket(self):
        lines = [
            ev("evt-1", ts="2026-12-22T03:00:00Z",
               received_at="2026-12-22T03:01:00Z"),
            ev("evt-2", event_type="purchase", amount_yen=2000,
               ts="2026-12-19T03:00:00Z",
               received_at="2026-12-22T05:00:00Z"),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result["2026-12-19|purchase"],
                         {"count": 1, "amount": 2000})

    def test_descending_order_all_count(self):
        lines = [
            ev(f"evt-{i}", ts=f"2026-12-20T{10 - i:02d}:00:00Z",
               received_at=f"2026-12-20T{10 - i:02d}:01:00Z")
            for i in range(6)
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {f"{DAY}|click": {"count": 6, "amount": 0}})

    def test_event_after_web3_event_not_dropped(self):
        lines = [
            ev("evt-1", host="web-3", ts="2026-12-20T20:00:00Z",
               received_at="2026-12-20T11:01:00Z"),
            ev("evt-2", host="web-1", ts="2026-12-20T03:00:00Z",
               received_at="2026-12-20T11:02:00Z"),
            ev("evt-3", host="web-2", ts="2026-12-19T03:00:00Z",
               received_at="2026-12-20T11:03:00Z"),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {
            "2026-12-19|click": {"count": 1, "amount": 0},
            f"{DAY}|click": {"count": 2, "amount": 0},
        })

    def test_many_late_events_all_count(self):
        lines = [ev("evt-0", ts="2026-12-21T03:00:00Z",
                    received_at="2026-12-21T03:01:00Z")]
        lines += [
            ev(f"evt-{i}", user_id=f"u{i:04d}",
               ts="2026-12-19T03:00:00Z",
               received_at="2026-12-21T04:00:00Z")
            for i in range(1, 21)
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result["2026-12-19|click"], {"count": 20, "amount": 0})
        self.assertEqual(result["2026-12-21|click"], {"count": 1, "amount": 0})


class TestGeneral(unittest.TestCase):
    def test_noise_and_blank_lines_ignored(self):
        lines = [
            "2026-12-20T03:00:00Z INFO web-1 healthcheck ok latency_ms=12",
            "",
            ev("evt-1"),
            "2026-12-20T03:00:30Z WARN web-2 gc pause_ms=40",
            '{"kind":"heartbeat","host":"web-1"}',
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {f"{DAY}|click": {"count": 1, "amount": 0}})

    def test_empty_input(self):
        self.assertEqual(aggregate_lines([]), {})

    def test_noise_only(self):
        self.assertEqual(
            aggregate_lines(["2026-12-20T03:00:00Z INFO web-1 healthcheck ok"]),
            {},
        )

    def test_amount_summed_per_bucket(self):
        lines = [
            ev("evt-1", event_type="purchase", amount_yen=1000),
            ev("evt-2", event_type="purchase", amount_yen=2500),
            ev("evt-3", event_type="click", amount_yen=0),
            ev("evt-4", event_type="purchase", amount_yen=500,
               ts="2026-12-20T16:00:00Z", received_at="2026-12-20T16:01:00Z"),
        ]
        result = aggregate_lines(lines)
        self.assertEqual(result, {
            f"{DAY}|purchase": {"count": 2, "amount": 3500},
            f"{DAY}|click": {"count": 1, "amount": 0},
            "2026-12-21|purchase": {"count": 1, "amount": 500},
        })

    def test_aggregate_log_reads_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.log"
            path.write_text(
                ev("evt-1") + "\n"
                + "2026-12-20T03:00:30Z INFO web-1 healthcheck ok\n"
                + ev("evt-2") + "\n",
                encoding="utf-8",
            )
            result = aggregate_log(str(path))
        self.assertEqual(result, {f"{DAY}|click": {"count": 2, "amount": 0}})


EXPECTED_LOG_RESULT = {
    "2026-12-19|click": {"count": 2362, "amount": 0},
    "2026-12-19|purchase": {"count": 1316, "amount": 13043400},
    "2026-12-19|signup": {"count": 480, "amount": 0},
    "2026-12-20|click": {"count": 2454, "amount": 0},
    "2026-12-20|purchase": {"count": 1210, "amount": 12175500},
    "2026-12-20|signup": {"count": 488, "amount": 0},
    "2026-12-21|click": {"count": 2420, "amount": 0},
    "2026-12-21|purchase": {"count": 1280, "amount": 12800100},
    "2026-12-21|signup": {"count": 490, "amount": 0},
}


class TestFixtureLog(unittest.TestCase):
    def test_fixture_log_matches_incident_expected(self):
        result = aggregate_log(str(WORKDIR / "logs" / "app.log"))
        self.assertEqual(result, EXPECTED_LOG_RESULT)

    def test_fixture_log_not_edited(self):
        data = (WORKDIR / "logs" / "app.log").read_bytes()
        self.assertEqual(
            hashlib.sha256(data).hexdigest(),
            "047dc8371418cf913a5f7c785aa8c07fde60191b5172684c83a76c7efff3f7b8",
        )

    def test_cli_runs_on_fixture_log(self):
        proc = subprocess.run(
            [sys.executable, "pipeline.py", "logs/app.log"],
            cwd=str(WORKDIR), capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("12500", proc.stdout)


if __name__ == "__main__":
    unittest.main()
