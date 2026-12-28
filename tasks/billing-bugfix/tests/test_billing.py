import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

sys.path.insert(0, os.environ["WORKDIR"])

from billing.coupons import (
    Coupon,
    CouponError,
    CouponStore,
    discount_for,
    is_valid_on,
    validate_coupon,
)
from billing.dates import (
    add_months,
    billing_periods,
    is_dst,
    local_to_utc,
    next_billing_date,
    prorate_amount,
    prorated_charge,
    utc_offset_at,
    utc_to_local,
)
from billing.invoices import (
    CreditLedger,
    Invoice,
    InvoiceError,
    InvoiceStatus,
    InvoiceStore,
    LineItem,
    compute_totals,
    finalize_invoice,
    late_fee,
    void_invoice,
)
from billing.money import (
    Money,
    allocate,
    format_money,
    parse_money,
    percentage_of,
    quantize_money,
)
from billing.plans import (
    ChangeTiming,
    annual_savings,
    cheapest_plan_for,
    get_plan,
    monthly_price_for_seats,
    plan_change_timing,
    price_for_interval,
)
from billing.reports import (
    aging_buckets,
    churn_rate,
    monthly_recurring_revenue,
    revenue_by_month,
)
from billing.subscriptions import (
    InvalidTransitionError,
    Status,
    cancel,
    cancel_overdue,
    create_subscription,
    expire_trial,
    is_entitled,
    mark_past_due,
    pause,
    process_period_end,
    recover_payment,
    resume,
    transition,
)
from billing.tax import calculate_tax, tax_inclusive_split, tax_rate_for
from billing.validation import (
    is_valid_email,
    luhn_check,
    mask_card,
    validate_idempotency_key,
    validate_postal_code,
)

D = Decimal


def make_invoice(**overrides):
    kwargs = dict(
        invoice_id="inv_000001",
        customer_id="cus_000001",
        currency="USD",
        lines=[LineItem("Team plan", 1, D("100.00"))],
        tax_country="JP",
    )
    kwargs.update(overrides)
    return Invoice(**kwargs)


def make_subscription(plan_id="team", start=date(2026, 1, 1), **kw):
    kw.setdefault("with_trial", False)
    return create_subscription("sub_000001", "cus_000001", plan_id, start, **kw)


class TestRoundingHalfUp(unittest.TestCase):
    def test_usd_ties_round_up(self):
        self.assertEqual(quantize_money("1.005", "USD"), D("1.01"))
        self.assertEqual(quantize_money("1.025", "USD"), D("1.03"))
        self.assertEqual(quantize_money("0.125", "USD"), D("0.13"))
        self.assertEqual(quantize_money("2.675", "USD"), D("2.68"))

    def test_negative_ties_round_away_from_zero(self):
        self.assertEqual(quantize_money("-1.005", "USD"), D("-1.01"))
        self.assertEqual(quantize_money("-0.125", "USD"), D("-0.13"))

    def test_zero_decimal_currency(self):
        self.assertEqual(quantize_money("1234.5", "JPY"), D("1235"))
        self.assertEqual(quantize_money("1233.5", "JPY"), D("1234"))
        self.assertEqual(quantize_money("99.4", "JPY"), D("99"))

    def test_three_decimal_currency(self):
        self.assertEqual(quantize_money("1.0005", "KWD"), D("1.001"))
        self.assertEqual(quantize_money("1.0025", "KWD"), D("1.003"))

    def test_money_construction_rounds_half_up(self):
        self.assertEqual(Money("1.005", "USD").amount, D("1.01"))
        self.assertEqual(Money("10.00", "USD") / 8, Money("1.25", "USD"))

    def test_tax_rounds_half_up(self):
        # 10% of 10.05 = 1.005 -> 1.01
        self.assertEqual(calculate_tax("10.05", "USD", "JP"), D("1.01"))
        # 10% of 20.25 = 2.025 -> 2.03
        self.assertEqual(calculate_tax("20.25", "USD", "JP"), D("2.03"))

    def test_percentage_rounds_half_up(self):
        self.assertEqual(percentage_of("100.05", "10", "USD"), D("10.01"))

    def test_coupon_percent_discount_rounds_half_up(self):
        coupon = Coupon(code="TEN", percent_off=D("10"))
        self.assertEqual(discount_for(coupon, "100.05", "USD"), D("10.01"))


class TestProration(unittest.TestCase):
    START = date(2026, 1, 1)
    END = date(2026, 2, 1)  # 31 days

    def test_change_day_is_credited(self):
        self.assertEqual(
            prorate_amount("31.00", "USD", self.START, self.END,
                           date(2026, 1, 16)),
            D("16.00"),
        )
        self.assertEqual(
            prorate_amount("31.00", "USD", self.START, self.END,
                           date(2026, 1, 31)),
            D("1.00"),
        )

    def test_period_boundaries(self):
        self.assertEqual(
            prorate_amount("31.00", "USD", self.START, self.END, self.START),
            D("31.00"),
        )
        self.assertEqual(
            prorate_amount("31.00", "USD", self.START, self.END, self.END),
            D("0.00"),
        )

    def test_non_round_amount(self):
        # 21 of 31 days remain: 100 * 21 / 31 = 67.7419... -> 67.74
        self.assertEqual(
            prorate_amount("100.00", "USD", self.START, self.END,
                           date(2026, 1, 11)),
            D("67.74"),
        )

    def test_february_period(self):
        # Feb 1 -> Mar 1 is 28 days; changing on Feb 15 leaves 14.
        self.assertEqual(
            prorate_amount("28.00", "USD", date(2026, 2, 1),
                           date(2026, 3, 1), date(2026, 2, 15)),
            D("14.00"),
        )

    def test_charge_covers_same_days_as_credit(self):
        credit = prorate_amount("62.00", "USD", self.START, self.END,
                                date(2026, 1, 16))
        charge = prorated_charge("62.00", "USD", self.START, self.END,
                                 date(2026, 1, 16))
        self.assertEqual(credit, D("32.00"))
        self.assertEqual(charge, D("32.00"))


class TestTimeZones(unittest.TestCase):
    def test_us_dst_offset(self):
        self.assertEqual(
            utc_offset_at("America/New_York", datetime(2026, 1, 15, 12)),
            timedelta(hours=-5),
        )
        self.assertEqual(
            utc_offset_at("America/New_York", datetime(2026, 7, 15, 12)),
            timedelta(hours=-4),
        )
        self.assertEqual(
            utc_offset_at("America/Los_Angeles", datetime(2026, 7, 15, 12)),
            timedelta(hours=-7),
        )

    def test_eu_dst_offset(self):
        self.assertEqual(
            utc_offset_at("Europe/London", datetime(2026, 1, 15, 12)),
            timedelta(hours=0),
        )
        self.assertEqual(
            utc_offset_at("Europe/London", datetime(2026, 7, 15, 12)),
            timedelta(hours=1),
        )
        self.assertEqual(
            utc_offset_at("Europe/Berlin", datetime(2026, 7, 15, 12)),
            timedelta(hours=2),
        )
        self.assertEqual(
            utc_offset_at("Europe/Berlin", datetime(2026, 1, 15, 12)),
            timedelta(hours=1),
        )

    def test_no_dst_zones(self):
        for month in (1, 7):
            self.assertEqual(
                utc_offset_at("Asia/Tokyo", datetime(2026, month, 15, 12)),
                timedelta(hours=9),
            )
            self.assertEqual(
                utc_offset_at("America/Phoenix",
                              datetime(2026, month, 15, 12)),
                timedelta(hours=-7),
            )

    def test_dst_window_boundaries_us(self):
        # 2026: DST starts Sun Mar 8, ends Sun Nov 1 (by local date).
        self.assertFalse(is_dst("America/New_York", datetime(2026, 3, 7, 12)))
        self.assertTrue(is_dst("America/New_York", datetime(2026, 3, 8, 12)))
        self.assertTrue(
            is_dst("America/New_York", datetime(2026, 10, 31, 12)))
        self.assertFalse(is_dst("America/New_York", datetime(2026, 11, 1, 12)))

    def test_dst_window_boundaries_eu(self):
        # 2026: DST starts Sun Mar 29, ends Sun Oct 25.
        self.assertFalse(is_dst("Europe/London", datetime(2026, 3, 28, 12)))
        self.assertTrue(is_dst("Europe/London", datetime(2026, 3, 29, 12)))
        self.assertTrue(is_dst("Europe/London", datetime(2026, 10, 24, 12)))
        self.assertFalse(is_dst("Europe/London", datetime(2026, 10, 25, 12)))

    def test_local_to_utc_summer_and_winter(self):
        self.assertEqual(
            local_to_utc(datetime(2026, 7, 15, 12), "America/New_York"),
            datetime(2026, 7, 15, 16, tzinfo=timezone.utc),
        )
        self.assertEqual(
            local_to_utc(datetime(2026, 1, 15, 12), "America/New_York"),
            datetime(2026, 1, 15, 17, tzinfo=timezone.utc),
        )
        self.assertEqual(
            local_to_utc(datetime(2026, 7, 15, 12), "Europe/London"),
            datetime(2026, 7, 15, 11, tzinfo=timezone.utc),
        )

    def test_utc_to_local_round_trip(self):
        for tz_name, local in [
            ("America/New_York", datetime(2026, 7, 15, 12)),
            ("Europe/Berlin", datetime(2026, 7, 15, 12)),
            ("Asia/Tokyo", datetime(2026, 1, 15, 12)),
        ]:
            self.assertEqual(utc_to_local(local_to_utc(local, tz_name),
                                          tz_name), local)


class TestAnchorDay(unittest.TestCase):
    def test_anchor_31_sequence(self):
        current = date(2026, 1, 31)
        expected = [date(2026, 2, 28), date(2026, 3, 31),
                    date(2026, 4, 30), date(2026, 5, 31),
                    date(2026, 6, 30), date(2026, 7, 31)]
        for want in expected:
            current = next_billing_date(current, 31)
            self.assertEqual(current, want)

    def test_anchor_31_leap_year(self):
        feb = next_billing_date(date(2024, 1, 31), 31)
        self.assertEqual(feb, date(2024, 2, 29))
        self.assertEqual(next_billing_date(feb, 31), date(2024, 3, 31))

    def test_anchor_30_and_29(self):
        feb = next_billing_date(date(2026, 1, 30), 30)
        self.assertEqual(feb, date(2026, 2, 28))
        self.assertEqual(next_billing_date(feb, 30), date(2026, 3, 30))
        feb29 = next_billing_date(date(2026, 1, 29), 29)
        self.assertEqual(feb29, date(2026, 2, 28))
        self.assertEqual(next_billing_date(feb29, 29), date(2026, 3, 29))

    def test_anchor_mid_month_and_year_rollover(self):
        self.assertEqual(next_billing_date(date(2026, 1, 15), 15),
                         date(2026, 2, 15))
        self.assertEqual(next_billing_date(date(2026, 12, 31), 31),
                         date(2027, 1, 31))

    def test_billing_periods_keep_anchor(self):
        periods = billing_periods(date(2026, 1, 31), 31, 3)
        self.assertEqual(
            periods,
            [(date(2026, 1, 31), date(2026, 2, 28)),
             (date(2026, 2, 28), date(2026, 3, 31)),
             (date(2026, 3, 31), date(2026, 4, 30))],
        )

    def test_subscription_renewal_keeps_anchor(self):
        sub = make_subscription(start=date(2026, 1, 31))
        self.assertEqual(sub.current_period_end, date(2026, 2, 28))
        self.assertTrue(process_period_end(sub, date(2026, 2, 28)))
        self.assertEqual(sub.current_period_start, date(2026, 2, 28))
        self.assertEqual(sub.current_period_end, date(2026, 3, 31))

    def test_add_months_still_clamps(self):
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(add_months(date(2026, 1, 31), 2), date(2026, 3, 31))
        self.assertEqual(add_months(date(2026, 3, 31), -1), date(2026, 2, 28))


class TestCouponWindow(unittest.TestCase):
    def setUp(self):
        self.coupon = Coupon(
            code="spring", percent_off=D("10"),
            starts_on=date(2026, 3, 1), expires_on=date(2026, 3, 31),
        )

    def test_inclusive_both_ends(self):
        self.assertFalse(is_valid_on(self.coupon, date(2026, 2, 28)))
        self.assertTrue(is_valid_on(self.coupon, date(2026, 3, 1)))
        self.assertTrue(is_valid_on(self.coupon, date(2026, 3, 31)))
        self.assertFalse(is_valid_on(self.coupon, date(2026, 4, 1)))

    def test_open_ended_coupon(self):
        coupon = Coupon(code="FOREVER", percent_off=D("5"))
        self.assertTrue(is_valid_on(coupon, date(2030, 1, 1)))
        expiring = Coupon(code="END", percent_off=D("5"),
                          expires_on=date(2026, 12, 31))
        self.assertTrue(is_valid_on(expiring, date(2026, 12, 31)))

    def test_validate_on_expiry_date(self):
        validate_coupon(self.coupon, date(2026, 3, 31))  # must not raise
        with self.assertRaises(CouponError) as ctx:
            validate_coupon(self.coupon, date(2026, 4, 1))
        self.assertEqual(ctx.exception.reason, "expired")
        with self.assertRaises(CouponError) as ctx:
            validate_coupon(self.coupon, date(2026, 2, 1))
        self.assertEqual(ctx.exception.reason, "not_started")

    def test_redeem_on_expiry_date_and_cap(self):
        store = CouponStore()
        store.add(Coupon(code="LAST", percent_off=D("10"),
                         expires_on=date(2026, 3, 31), max_redemptions=1))
        store.redeem("last", date(2026, 3, 31))
        with self.assertRaises(CouponError) as ctx:
            store.redeem("LAST", date(2026, 3, 31))
        self.assertEqual(ctx.exception.reason, "exhausted")

    def test_list_active_includes_expiry_date(self):
        store = CouponStore()
        store.add(self.coupon)
        self.assertEqual(
            [c.code for c in store.list_active(date(2026, 3, 31))],
            ["SPRING"],
        )
        self.assertEqual(store.list_active(date(2026, 4, 1)), [])

    def test_discount_caps_and_restrictions(self):
        coupon = Coupon(code="FLAT", amount_off=D("50.00"),
                        plan_ids=frozenset({"team"}),
                        min_subtotal=D("40.00"))
        self.assertEqual(discount_for(coupon, "30.00", "USD"), D("30.00"))
        with self.assertRaises(CouponError) as ctx:
            validate_coupon(coupon, date(2026, 3, 1), plan_id="solo",
                            subtotal=D("100"))
        self.assertEqual(ctx.exception.reason, "plan_mismatch")
        with self.assertRaises(CouponError) as ctx:
            validate_coupon(coupon, date(2026, 3, 1), plan_id="team",
                            subtotal=D("39.99"))
        self.assertEqual(ctx.exception.reason, "below_minimum")


class TestSubscriptionLifecycle(unittest.TestCase):
    def test_past_due_recovers(self):
        sub = make_subscription()
        mark_past_due(sub, date(2026, 2, 1))
        recover_payment(sub, date(2026, 2, 3))
        self.assertEqual(sub.status, Status.ACTIVE)
        self.assertIsNone(sub.past_due_since)

    def test_canceled_is_terminal(self):
        sub = make_subscription()
        transition(sub, Status.CANCELED, on_date=date(2026, 1, 15))
        for target in (Status.ACTIVE, Status.TRIALING, Status.PAUSED,
                       Status.PAST_DUE):
            with self.assertRaises(InvalidTransitionError):
                transition(sub, target)
        with self.assertRaises(InvalidTransitionError):
            resume(sub)

    def test_resume_only_from_paused(self):
        sub = make_subscription()
        pause(sub, date(2026, 1, 10))
        resume(sub, date(2026, 1, 20))
        self.assertEqual(sub.status, Status.ACTIVE)

    def test_illegal_transitions_rejected(self):
        sub = make_subscription()
        with self.assertRaises(InvalidTransitionError):
            transition(sub, Status.TRIALING)
        trial = create_subscription("sub_000002", "cus_000001", "team",
                                    date(2026, 1, 1), with_trial=True)
        self.assertEqual(trial.status, Status.TRIALING)
        with self.assertRaises(InvalidTransitionError):
            transition(trial, Status.PAST_DUE)

    def test_cancel_at_period_end(self):
        sub = make_subscription()
        cancel(sub, at_period_end=True, on_date=date(2026, 1, 15))
        self.assertEqual(sub.status, Status.ACTIVE)
        self.assertTrue(sub.cancel_at_period_end)
        self.assertFalse(process_period_end(sub, date(2026, 1, 20)))
        self.assertFalse(process_period_end(sub, date(2026, 2, 1)))
        self.assertEqual(sub.status, Status.CANCELED)

    def test_trial_cancel_is_immediate(self):
        trial = create_subscription("sub_000003", "cus_000001", "team",
                                    date(2026, 1, 1), with_trial=True)
        cancel(trial, at_period_end=True, on_date=date(2026, 1, 5))
        self.assertEqual(trial.status, Status.CANCELED)

    def test_grace_period_and_overdue_cancel(self):
        sub = make_subscription()
        mark_past_due(sub, date(2026, 2, 1))
        self.assertTrue(is_entitled(sub, date(2026, 2, 8)))
        self.assertFalse(is_entitled(sub, date(2026, 2, 9)))
        self.assertFalse(cancel_overdue(sub, date(2026, 2, 8)))
        self.assertTrue(cancel_overdue(sub, date(2026, 2, 9)))
        self.assertEqual(sub.status, Status.CANCELED)

    def test_trial_expiry_converts(self):
        trial = create_subscription("sub_000004", "cus_000001", "team",
                                    date(2026, 1, 1), with_trial=True)
        self.assertFalse(expire_trial(trial, date(2026, 1, 14)))
        self.assertTrue(expire_trial(trial, date(2026, 1, 15)))
        self.assertEqual(trial.status, Status.ACTIVE)


class TestInvoiceTotals(unittest.TestCase):
    def test_worked_example(self):
        totals = compute_totals(make_invoice(
            discount_amount=D("10.00"), credit_amount=D("20.00")))
        self.assertEqual(totals.subtotal, D("100.00"))
        self.assertEqual(totals.discount, D("10.00"))
        self.assertEqual(totals.credits, D("20.00"))
        self.assertEqual(totals.taxable, D("70.00"))
        self.assertEqual(totals.tax, D("7.00"))
        self.assertEqual(totals.total, D("77.00"))

    def test_credits_without_discount(self):
        totals = compute_totals(make_invoice(credit_amount=D("30.00")))
        self.assertEqual(totals.taxable, D("70.00"))
        self.assertEqual(totals.tax, D("7.00"))
        self.assertEqual(totals.total, D("77.00"))

    def test_credits_capped_at_after_discount_amount(self):
        totals = compute_totals(make_invoice(
            lines=[LineItem("Solo plan", 1, D("50.00"))],
            discount_amount=D("10.00"), credit_amount=D("100.00")))
        self.assertEqual(totals.credits, D("40.00"))
        self.assertEqual(totals.taxable, D("0.00"))
        self.assertEqual(totals.tax, D("0.00"))
        self.assertEqual(totals.total, D("0.00"))

    def test_discount_capped_at_subtotal(self):
        totals = compute_totals(make_invoice(
            discount_amount=D("150.00"), credit_amount=D("20.00")))
        self.assertEqual(totals.discount, D("100.00"))
        self.assertEqual(totals.credits, D("0.00"))
        self.assertEqual(totals.total, D("0.00"))

    def test_no_credits_no_discount(self):
        totals = compute_totals(make_invoice())
        self.assertEqual(totals.taxable, D("100.00"))
        self.assertEqual(totals.tax, D("10.00"))
        self.assertEqual(totals.total, D("110.00"))

    def test_us_state_tax_with_credits(self):
        # CA 7.25% on (200 - 50) = 150 -> tax 10.875 -> 10.88
        totals = compute_totals(make_invoice(
            lines=[LineItem("Business plan", 1, D("200.00"))],
            credit_amount=D("50.00"),
            tax_country="US", tax_region="CA"))
        self.assertEqual(totals.taxable, D("150.00"))
        self.assertEqual(totals.tax, D("10.88"))
        self.assertEqual(totals.total, D("160.88"))

    def test_multiple_lines_and_exempt_category(self):
        totals = compute_totals(make_invoice(
            lines=[LineItem("Seats", 3, D("9.00")),
                   LineItem("Base", 1, D("49.00"))],
            credit_amount=D("16.00"), tax_category="education"))
        self.assertEqual(totals.subtotal, D("76.00"))
        self.assertEqual(totals.taxable, D("60.00"))
        self.assertEqual(totals.tax, D("0.00"))
        self.assertEqual(totals.total, D("60.00"))


class TestIdempotency(unittest.TestCase):
    def setUp(self):
        self.store = InvoiceStore()
        self.invoice = self.store.create_invoice(
            "cus_000001", "USD", [LineItem("Team plan", 1, D("49.00"))],
            tax_country="JP")
        finalize_invoice(self.invoice, date(2026, 1, 1))

    def test_charge_retry_returns_original(self):
        first = self.store.charge(self.invoice.invoice_id,
                                  self.invoice.total,
                                  idempotency_key="attempt-0001")
        second = self.store.charge(self.invoice.invoice_id,
                                   self.invoice.total,
                                   idempotency_key="attempt-0001")
        self.assertEqual(first.payment_id, second.payment_id)
        self.assertEqual(len(self.invoice.payments), 1)
        self.assertEqual(self.invoice.status, InvoiceStatus.PAID)
        self.assertEqual(self.invoice.amount_paid, self.invoice.total)

    def test_charge_retry_partial_payment(self):
        first = self.store.charge(self.invoice.invoice_id, D("20.00"),
                                  idempotency_key="attempt-0002")
        second = self.store.charge(self.invoice.invoice_id, D("20.00"),
                                   idempotency_key="attempt-0002")
        self.assertEqual(first.payment_id, second.payment_id)
        self.assertEqual(self.invoice.amount_paid, D("20.00"))
        self.assertEqual(self.invoice.status, InvoiceStatus.OPEN)

    def test_different_keys_charge_separately(self):
        self.store.charge(self.invoice.invoice_id, D("20.00"),
                          idempotency_key="attempt-0003")
        self.store.charge(self.invoice.invoice_id, D("20.00"),
                          idempotency_key="attempt-0004")
        self.assertEqual(len(self.invoice.payments), 2)
        self.assertEqual(self.invoice.amount_paid, D("40.00"))

    def test_charge_without_key_always_records(self):
        self.store.charge(self.invoice.invoice_id, D("10.00"))
        self.store.charge(self.invoice.invoice_id, D("10.00"))
        self.assertEqual(len(self.invoice.payments), 2)

    def test_create_invoice_retry_returns_original(self):
        store = InvoiceStore()
        first = store.create_invoice(
            "cus_000001", "USD", [LineItem("Team", 1, D("49.00"))],
            idempotency_key="create-0001")
        second = store.create_invoice(
            "cus_000001", "USD", [LineItem("Other", 1, D("999.00"))],
            idempotency_key="create-0001")
        self.assertEqual(first.invoice_id, second.invoice_id)
        self.assertEqual(second.subtotal, D("49.00"))
        other_customer = store.create_invoice(
            "cus_000002", "USD", [LineItem("Team", 1, D("49.00"))],
            idempotency_key="create-0001")
        self.assertNotEqual(first.invoice_id, other_customer.invoice_id)


class TestRegressionCatalogueTaxMoney(unittest.TestCase):
    def test_plan_pricing(self):
        team = get_plan("team")
        self.assertEqual(monthly_price_for_seats(team, 5), D("49.00"))
        self.assertEqual(monthly_price_for_seats(team, 7), D("67.00"))
        self.assertEqual(price_for_interval(team, 5, "annual"), D("490.00"))
        self.assertEqual(annual_savings(team, 5), D("98.00"))
        with self.assertRaises(ValueError):
            monthly_price_for_seats(team, 26)

    def test_plan_change_timing_and_cheapest(self):
        self.assertEqual(
            plan_change_timing(get_plan("team"), get_plan("growth"), 5),
            ChangeTiming.IMMEDIATE_PRORATED)
        self.assertEqual(
            plan_change_timing(get_plan("growth"), get_plan("team"), 5),
            ChangeTiming.NEXT_PERIOD)
        cheapest = cheapest_plan_for({"sso"}, 10)
        self.assertEqual(cheapest.plan_id, "business")

    def test_tax_tables(self):
        self.assertEqual(tax_rate_for("DE"), D("0.19"))
        self.assertEqual(tax_rate_for("DE", category="book"), D("0.07"))
        self.assertEqual(tax_rate_for("US", region="CA"), D("0.0725"))
        self.assertEqual(tax_rate_for("CA", region="ON"), D("0.13"))
        self.assertEqual(tax_rate_for("JP", category="charity"), D("0"))
        with self.assertRaises(ValueError):
            tax_rate_for("US")
        with self.assertRaises(ValueError):
            tax_rate_for("ZZ")
        net, tax = tax_inclusive_split("110.00", "USD", "JP")
        self.assertEqual((net, tax), (D("100.00"), D("10.00")))

    def test_money_allocation_and_format(self):
        parts = allocate("100.00", [1, 1, 1], "USD")
        self.assertEqual(sum(parts), D("100.00"))
        self.assertEqual(parts, [D("33.34"), D("33.33"), D("33.33")])
        self.assertEqual(format_money(Money("1235", "JPY")), "¥1,235")
        self.assertEqual(parse_money("1,234.56", "USD"),
                         Money("1234.56", "USD"))
        with self.assertRaises(ValueError):
            Money("1.00", "USD") + Money("1.00", "EUR")
        with self.assertRaises(ValueError):
            Money(1.5, "USD")


class TestRegressionInvoicesReportsValidation(unittest.TestCase):
    def test_finalize_partial_and_void_rules(self):
        invoice = make_invoice()
        finalize_invoice(invoice, date(2026, 1, 1))
        self.assertEqual(invoice.due_on, date(2026, 1, 31))
        self.assertTrue(invoice.is_overdue(date(2026, 2, 1)))
        self.assertFalse(invoice.is_overdue(date(2026, 1, 31)))
        # 30 days overdue on 110.00 at 1.5%/month -> 1.65
        self.assertEqual(late_fee(invoice, date(2026, 3, 2)), D("1.65"))
        store = InvoiceStore()
        stored = store.create_invoice(
            "cus_000001", "USD", [LineItem("Team plan", 1, D("100.00"))],
            tax_country="JP")
        finalize_invoice(stored, date(2026, 1, 1))
        store.charge(stored.invoice_id, D("110.00"))
        invoice = stored
        self.assertEqual(invoice.status, InvoiceStatus.PAID)
        with self.assertRaises(InvoiceError):
            void_invoice(invoice)

    def test_credit_ledger(self):
        ledger = CreditLedger()
        ledger.grant("cus_000001", "50.00", "USD")
        self.assertEqual(ledger.apply("cus_000001", "20.00", "USD"),
                         D("20.00"))
        self.assertEqual(ledger.balance("cus_000001", "USD"), D("30.00"))
        self.assertEqual(ledger.apply("cus_000001", "99.00", "USD"),
                         D("30.00"))
        self.assertEqual(ledger.balance("cus_000001", "USD"), D("0.00"))

    def test_reports(self):
        subs = [make_subscription(),
                create_subscription("sub_000002", "cus_000002", "solo",
                                    date(2026, 1, 1), with_trial=True)]
        self.assertEqual(monthly_recurring_revenue(subs), D("49.00"))
        self.assertEqual(churn_rate(5, 100), D("0.0500"))
        invoice = make_invoice()
        finalize_invoice(invoice, date(2026, 1, 1))
        buckets = aging_buckets([invoice], date(2026, 2, 15))
        self.assertEqual(buckets["1-30"], D("110.00"))
        self.assertEqual(buckets["current"], D("0.00"))
        store = InvoiceStore()
        paid = store.create_invoice(
            "cus_000001", "USD", [LineItem("Team plan", 1, D("100.00"))],
            tax_country="JP")
        finalize_invoice(paid, date(2026, 1, 5))
        store.charge(paid.invoice_id, paid.total)
        self.assertEqual(revenue_by_month([paid]),
                         {"2026-01": D("110.00")})

    def test_validation_helpers(self):
        self.assertTrue(is_valid_email("a@example.com"))
        self.assertFalse(is_valid_email("not-an-email"))
        self.assertTrue(luhn_check("4242424242424242"))
        self.assertFalse(luhn_check("4242424242424241"))
        self.assertEqual(mask_card("4242424242424242"),
                         "************4242")
        self.assertEqual(validate_postal_code("JP", "272-0143"),
                         "272-0143")
        with self.assertRaises(ValueError):
            validate_postal_code("JP", "12345")
        self.assertEqual(validate_idempotency_key("attempt-0001"),
                         "attempt-0001")
        with self.assertRaises(ValueError):
            validate_idempotency_key("short")


if __name__ == "__main__":
    unittest.main()
