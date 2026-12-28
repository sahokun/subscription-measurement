"""Subscription billing service.

The authoritative behaviour specification lives in the README.md next
to this package.  Modules:

- ``money``         amounts, currencies, rounding, allocation
- ``tax``           consumption tax / VAT rates and calculation
- ``dates``         billing periods, anchors, proration, time zones
- ``plans``         plan catalogue and seat pricing
- ``coupons``       discount coupons and redemption
- ``subscriptions`` subscription lifecycle state machine
- ``invoices``      invoices, payments, credits, idempotency
- ``validation``    input validation helpers
- ``reports``       aggregate reporting projections
"""

from .coupons import Coupon, CouponError, CouponStore
from .dates import (
    add_months,
    billing_periods,
    local_to_utc,
    next_billing_date,
    prorate_amount,
    utc_offset_at,
    utc_to_local,
)
from .invoices import (
    CreditLedger,
    Invoice,
    InvoiceStatus,
    InvoiceStore,
    LineItem,
    compute_totals,
)
from .money import Money, format_money, parse_money, quantize_money
from .plans import Plan, get_plan, list_plans, monthly_price_for_seats
from .subscriptions import (
    InvalidTransitionError,
    Status,
    Subscription,
    create_subscription,
)
from .tax import calculate_tax, tax_rate_for

__version__ = "1.4.2"

__all__ = [
    "Coupon",
    "CouponError",
    "CouponStore",
    "CreditLedger",
    "InvalidTransitionError",
    "Invoice",
    "InvoiceStatus",
    "InvoiceStore",
    "LineItem",
    "Money",
    "Plan",
    "Status",
    "Subscription",
    "add_months",
    "billing_periods",
    "calculate_tax",
    "compute_totals",
    "create_subscription",
    "format_money",
    "get_plan",
    "list_plans",
    "local_to_utc",
    "monthly_price_for_seats",
    "next_billing_date",
    "parse_money",
    "prorate_amount",
    "quantize_money",
    "tax_rate_for",
    "utc_offset_at",
    "utc_to_local",
]
