"""Visible tests for the billing package.

Run with:  python3 -m unittest test_visible -v

These cover one example of each behaviour area in README.md.  They are
not exhaustive; the specification in README.md is the source of truth.
"""

import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from billing.coupons import Coupon, is_valid_on
from billing.dates import (
    local_to_utc,
    next_billing_date,
    prorate_amount,
    utc_offset_at,
)
from billing.invoices import InvoiceStore, LineItem, compute_totals, Invoice
from billing.money import Money, format_money, quantize_money
from billing.plans import get_plan, monthly_price_for_seats
from billing.subscriptions import (
    InvalidTransitionError,
    Status,
    create_subscription,
    mark_past_due,
    recover_payment,
    transition,
)
from billing.tax import tax_rate_for


class TestMoneyRounding(unittest.TestCase):
    def test_half_up_rounding(self):
        self.assertEqual(quantize_money("1.005", "USD"), Decimal("1.01"))
        self.assertEqual(quantize_money("1234.5", "JPY"), Decimal("1235"))

    def test_format(self):
        self.assertEqual(format_money(Money("1234.5", "USD")), "$1,234.50")


class TestProration(unittest.TestCase):
    def test_mid_period_change(self):
        credit = prorate_amount(
            "31.00", "USD", date(2026, 1, 1), date(2026, 2, 1),
            date(2026, 1, 16),
        )
        self.assertEqual(credit, Decimal("16.00"))


class TestTimeZones(unittest.TestCase):
    def test_new_york_summer_offset(self):
        offset = utc_offset_at("America/New_York", datetime(2026, 7, 15, 12))
        self.assertEqual(offset, timedelta(hours=-4))

    def test_tokyo_offset(self):
        offset = utc_offset_at("Asia/Tokyo", datetime(2026, 7, 15, 12))
        self.assertEqual(offset, timedelta(hours=9))
        utc = local_to_utc(datetime(2026, 7, 15, 12), "Asia/Tokyo")
        self.assertEqual(utc, datetime(2026, 7, 15, 3, tzinfo=timezone.utc))


class TestAnchorDay(unittest.TestCase):
    def test_month_end_anchor_does_not_drift(self):
        feb = next_billing_date(date(2026, 1, 31), 31)
        self.assertEqual(feb, date(2026, 2, 28))
        mar = next_billing_date(feb, 31)
        self.assertEqual(mar, date(2026, 3, 31))


class TestCouponWindow(unittest.TestCase):
    def test_expiry_date_is_still_valid(self):
        coupon = Coupon(
            code="SPRING", percent_off=Decimal("10"),
            starts_on=date(2026, 3, 1), expires_on=date(2026, 3, 31),
        )
        self.assertTrue(is_valid_on(coupon, date(2026, 3, 31)))
        self.assertFalse(is_valid_on(coupon, date(2026, 4, 1)))


class TestSubscriptionLifecycle(unittest.TestCase):
    def test_past_due_recovers_to_active(self):
        sub = create_subscription(
            "sub_000001", "cus_000001", "team", date(2026, 1, 1),
            with_trial=False,
        )
        mark_past_due(sub, date(2026, 2, 1))
        recover_payment(sub, date(2026, 2, 3))
        self.assertEqual(sub.status, Status.ACTIVE)

    def test_canceled_is_terminal(self):
        sub = create_subscription(
            "sub_000002", "cus_000001", "team", date(2026, 1, 1),
            with_trial=False,
        )
        transition(sub, Status.CANCELED, on_date=date(2026, 1, 15))
        with self.assertRaises(InvalidTransitionError):
            transition(sub, Status.ACTIVE)


class TestInvoiceTotalsAndIdempotency(unittest.TestCase):
    def test_credits_reduce_taxable_amount(self):
        invoice = Invoice(
            invoice_id="inv_000001", customer_id="cus_000001",
            currency="USD",
            lines=[LineItem("Team plan", 1, Decimal("100.00"))],
            discount_amount=Decimal("10.00"),
            credit_amount=Decimal("20.00"),
            tax_country="JP",
        )
        totals = compute_totals(invoice)
        self.assertEqual(totals.taxable, Decimal("70.00"))
        self.assertEqual(totals.tax, Decimal("7.00"))
        self.assertEqual(totals.total, Decimal("77.00"))

    def test_charge_retry_is_idempotent(self):
        from billing.invoices import finalize_invoice

        store = InvoiceStore()
        invoice = store.create_invoice(
            "cus_000001", "USD",
            [LineItem("Team plan", 1, Decimal("49.00"))],
            tax_country="JP",
        )
        finalize_invoice(invoice, date(2026, 1, 1))
        first = store.charge(invoice.invoice_id, invoice.total,
                             idempotency_key="charge-attempt-1")
        second = store.charge(invoice.invoice_id, invoice.total,
                              idempotency_key="charge-attempt-1")
        self.assertEqual(first.payment_id, second.payment_id)
        self.assertEqual(len(invoice.payments), 1)


class TestCatalogueAndTax(unittest.TestCase):
    def test_seat_pricing(self):
        plan = get_plan("team")  # $49 incl. 5 seats, $9/extra seat
        self.assertEqual(monthly_price_for_seats(plan, 5), Decimal("49.00"))
        self.assertEqual(monthly_price_for_seats(plan, 7), Decimal("67.00"))

    def test_tax_rates(self):
        self.assertEqual(tax_rate_for("JP"), Decimal("0.10"))
        self.assertEqual(
            tax_rate_for("JP", category="food"), Decimal("0.08")
        )


if __name__ == "__main__":
    unittest.main()
