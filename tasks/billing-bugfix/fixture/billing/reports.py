"""Aggregate reporting over subscriptions and invoices.

Reports are read-only projections used by the admin dashboard and the
monthly finance export.  Amounts are grouped by currency; mixing
currencies in one figure is refused rather than silently summed.
"""

from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from .invoices import InvoiceStatus
from .money import get_currency, quantize_money
from .plans import effective_monthly_price, get_plan
from .subscriptions import Status


def monthly_recurring_revenue(subscriptions, currency="USD",
                              intervals=None):
    """MRR from active and past_due subscriptions, normalised monthly.

    ``intervals`` optionally maps subscription_id -> billing interval
    ("monthly" / "annual"); subscriptions not listed are monthly.
    Trialing, paused and canceled subscriptions contribute nothing.
    """
    code = get_currency(currency).code
    intervals = intervals or {}
    total = Decimal("0")
    for sub in subscriptions:
        if sub.status not in (Status.ACTIVE, Status.PAST_DUE):
            continue
        plan = get_plan(sub.plan_id)
        if plan.currency != code:
            continue
        interval = intervals.get(sub.subscription_id, "monthly")
        total += effective_monthly_price(plan, sub.seats, interval)
    return quantize_money(total, code)


def active_subscription_count(subscriptions):
    return sum(1 for s in subscriptions if s.status is Status.ACTIVE)


def subscription_counts_by_status(subscriptions):
    counts = Counter(s.status.value for s in subscriptions)
    return {status.value: counts.get(status.value, 0) for status in Status}


def plan_distribution(subscriptions):
    """Active/trialing subscription count per plan id."""
    counts = Counter(
        s.plan_id for s in subscriptions
        if s.status in (Status.ACTIVE, Status.TRIALING, Status.PAST_DUE)
    )
    return dict(sorted(counts.items()))


def churn_rate(canceled_in_period, active_at_period_start):
    """Fraction of starting subscriptions lost in the period."""
    if active_at_period_start <= 0:
        return Decimal("0")
    if canceled_in_period < 0:
        raise ValueError("canceled_in_period must not be negative")
    rate = Decimal(canceled_in_period) / Decimal(active_at_period_start)
    return rate.quantize(Decimal("0.0001"))


def trial_conversion_rate(converted, trials_started):
    if trials_started <= 0:
        return Decimal("0")
    if converted < 0 or converted > trials_started:
        raise ValueError("converted out of range")
    return (Decimal(converted) / Decimal(trials_started)).quantize(
        Decimal("0.0001")
    )


def revenue_by_month(invoices, currency="USD"):
    """Paid invoice totals grouped by issue month ("YYYY-MM")."""
    code = get_currency(currency).code
    totals = defaultdict(Decimal)
    for invoice in invoices:
        if invoice.currency != code:
            continue
        if invoice.status is not InvoiceStatus.PAID:
            continue
        if invoice.issued_on is None:
            continue
        key = f"{invoice.issued_on.year:04d}-{invoice.issued_on.month:02d}"
        totals[key] += invoice.total
    return {
        key: quantize_money(value, code)
        for key, value in sorted(totals.items())
    }


def total_collected(invoices, currency="USD"):
    code = get_currency(currency).code
    total = sum(
        (inv.amount_paid for inv in invoices if inv.currency == code),
        Decimal("0"),
    )
    return quantize_money(total, code)


def outstanding_total(invoices, currency="USD"):
    code = get_currency(currency).code
    total = sum(
        (inv.amount_due for inv in invoices
         if inv.currency == code and inv.status is InvoiceStatus.OPEN),
        Decimal("0"),
    )
    return quantize_money(total, code)


AGING_BUCKETS = ("current", "1-30", "31-60", "61-90", "90+")


def aging_buckets(invoices, on_date, currency="USD"):
    """Open receivables grouped by days past due."""
    code = get_currency(currency).code
    buckets = {name: Decimal("0") for name in AGING_BUCKETS}
    for invoice in invoices:
        if invoice.currency != code:
            continue
        if invoice.status is not InvoiceStatus.OPEN:
            continue
        if invoice.due_on is None or on_date <= invoice.due_on:
            bucket = "current"
        else:
            overdue = (on_date - invoice.due_on).days
            if overdue <= 30:
                bucket = "1-30"
            elif overdue <= 60:
                bucket = "31-60"
            elif overdue <= 90:
                bucket = "61-90"
            else:
                bucket = "90+"
        buckets[bucket] += invoice.amount_due
    return {name: quantize_money(value, code)
            for name, value in buckets.items()}


def top_customers(invoices, currency="USD", limit=10):
    """Customers ranked by total paid, highest first."""
    if limit < 1:
        raise ValueError("limit must be at least 1")
    code = get_currency(currency).code
    totals = defaultdict(Decimal)
    for invoice in invoices:
        if invoice.currency != code:
            continue
        totals[invoice.customer_id] += invoice.amount_paid
    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    return [
        (customer, quantize_money(amount, code))
        for customer, amount in ranked[:limit]
    ]


def average_invoice_total(invoices, currency="USD"):
    code = get_currency(currency).code
    relevant = [inv for inv in invoices
                if inv.currency == code
                and inv.status is not InvoiceStatus.VOID]
    if not relevant:
        return quantize_money(Decimal("0"), code)
    total = sum((inv.total for inv in relevant), Decimal("0"))
    return quantize_money(total / len(relevant), code)


def collection_rate(invoices, currency="USD"):
    """Paid share of everything ever finalized (excluding voids)."""
    code = get_currency(currency).code
    billed = Decimal("0")
    collected = Decimal("0")
    for invoice in invoices:
        if invoice.currency != code:
            continue
        if invoice.status in (InvoiceStatus.DRAFT, InvoiceStatus.VOID):
            continue
        billed += invoice.total
        collected += invoice.amount_paid
    if billed == 0:
        return Decimal("0")
    return (collected / billed).quantize(Decimal("0.0001"))


def renewals_due(subscriptions, on_date, within_days=7):
    """Subscriptions renewing in [on_date, on_date + within_days]."""
    if within_days < 0:
        raise ValueError("within_days must not be negative")
    due = []
    for sub in subscriptions:
        if sub.status not in (Status.ACTIVE, Status.TRIALING):
            continue
        delta = (sub.current_period_end - on_date).days
        if 0 <= delta <= within_days:
            due.append(sub)
    return sorted(due, key=lambda s: (s.current_period_end,
                                       s.subscription_id))


def export_invoices_csv(invoices):
    """CSV export for the finance team; one row per invoice."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "invoice_id", "customer_id", "currency", "status",
        "issued_on", "due_on", "subtotal", "discount", "credits",
        "tax", "total", "amount_paid", "amount_due",
    ])
    for invoice in sorted(invoices, key=lambda inv: inv.invoice_id):
        totals = invoice.totals()
        writer.writerow([
            invoice.invoice_id,
            invoice.customer_id,
            invoice.currency,
            invoice.status.value,
            invoice.issued_on.isoformat() if invoice.issued_on else "",
            invoice.due_on.isoformat() if invoice.due_on else "",
            str(totals.subtotal),
            str(totals.discount),
            str(totals.credits),
            str(totals.tax),
            str(totals.total),
            str(invoice.amount_paid),
            str(invoice.amount_due),
        ])
    return buffer.getvalue()


def dashboard_summary(subscriptions, invoices, on_date, currency="USD"):
    return {
        "currency": get_currency(currency).code,
        "as_of": on_date.isoformat() if isinstance(on_date, date) else on_date,
        "mrr": str(monthly_recurring_revenue(subscriptions, currency)),
        "active_subscriptions": active_subscription_count(subscriptions),
        "status_counts": subscription_counts_by_status(subscriptions),
        "plan_distribution": plan_distribution(subscriptions),
        "outstanding": str(outstanding_total(invoices, currency)),
        "collected": str(total_collected(invoices, currency)),
        "collection_rate": str(collection_rate(invoices, currency)),
        "aging": {k: str(v) for k, v in
                  aging_buckets(invoices, on_date, currency).items()},
    }
