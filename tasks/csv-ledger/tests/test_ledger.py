import os
import sys
import unittest
from decimal import Decimal

sys.path.insert(0, os.environ["WORKDIR"])
from ledger import summarize_ledger

HEADER = "id,account,kind,amount\n"


class TestLedger(unittest.TestCase):
    def test_header_only(self):
        self.assertEqual(summarize_ledger(HEADER), {})

    def test_basic(self):
        text = HEADER + "1,alice,deposit,1000.00\n2,alice,withdraw,250.50\n3,bob,deposit,10\n"
        self.assertEqual(
            summarize_ledger(text),
            {"alice": Decimal("749.50"), "bob": Decimal("10")},
        )

    def test_refund_adds_back(self):
        text = HEADER + "1,a,deposit,100\n2,a,withdraw,100\n3,a,refund,100\n"
        self.assertEqual(summarize_ledger(text), {"a": Decimal("100")})

    def test_duplicate_id_ignored(self):
        text = HEADER + "1,a,deposit,100\n1,a,deposit,999\n2,a,withdraw,40\n"
        self.assertEqual(summarize_ledger(text), {"a": Decimal("60")})

    def test_decimal_precision(self):
        text = HEADER + "1,a,deposit,0.10\n2,a,deposit,0.20\n"
        self.assertEqual(summarize_ledger(text), {"a": Decimal("0.30")})

    def test_zero_balance_kept_and_blank_lines(self):
        text = HEADER + "\n1,a,deposit,50\n\n2,a,withdraw,50\n"
        self.assertEqual(summarize_ledger(text), {"a": Decimal("0")})

    def test_invalid_kind(self):
        with self.assertRaises(ValueError):
            summarize_ledger(HEADER + "1,a,transfer,10\n")

    def test_invalid_amount(self):
        with self.assertRaises(ValueError):
            summarize_ledger(HEADER + "1,a,deposit,abc\n")

    def test_wrong_columns(self):
        with self.assertRaises(ValueError):
            summarize_ledger(HEADER + "1,a,deposit\n")


if __name__ == "__main__":
    unittest.main()
