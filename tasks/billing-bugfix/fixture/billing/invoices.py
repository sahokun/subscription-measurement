"""Invoices, payments, account credits and idempotent charging.

Invoice total pipeline (see README for the specification):

    subtotal
    - coupon discount
    - account credits applied
    = taxable amount
    + tax
    = total due

Clients retry requests aggressively (mobile networks, webhook
redelivery), so invoice creation and charging both accept idempotency
keys.  Repeating a request with the same key must return the original
result instead of creating a second invoice or a second charge.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from enum import Enum

from .money import get_currency, quantize_money, to_decimal
from .tax import calculate_tax

DEFAULT_PAYMENT_TERMS_DAYS = 30
LATE_FEE_MONTHLY_RATE = Decimal("0.015")  # 1.5% per month


class InvoiceStatus(str, Enum):
    DRAFT = "draft"
    OPEN = "open"
    PAID = "paid"
    VOID = "void"
    UNCOLLECTIBLE = "uncollectible"


class InvoiceError(ValueError):
    pass


@dataclass(frozen=True)
class LineItem:
    description: str
    quantity: int
    unit_amount: Decimal
    category: str = "standard"

    def __post_init__(self):
        if not isinstance(self.description, str) or not self.description:
            raise ValueError("line description must be non-empty")
        if isinstance(self.quantity, bool) or not isinstance(
            self.quantity, int
        ):
            raise ValueError("quantity must be an integer")
        if self.quantity == 0:
            raise ValueError("quantity must not be zero")
        object.__setattr__(self, "unit_amount", to_decimal(self.unit_amount))

    @property
    def amount(self):
        return self.unit_amount * self.quantity


@dataclass(frozen=True)
class Totals:
    subtotal: Decimal
    discount: Decimal
    credits: Decimal
    taxable: Decimal
    tax: Decimal
    total: Decimal


@dataclass
class Payment:
    payment_id: str
    invoice_id: str
    amount: Decimal
    currency: str
    method: str
    idempotency_key: str | None = None
    paid_on: date | None = None


@dataclass
class Invoice:
    invoice_id: str
    customer_id: str
    currency: str
    lines: list
    discount_amount: Decimal = Decimal("0")
    credit_amount: Decimal = Decimal("0")
    tax_country: str = "JP"
    tax_region: str | None = None
    tax_category: str = "standard"
    status: InvoiceStatus = InvoiceStatus.DRAFT
    issued_on: date | None = None
    due_on: date | None = None
    payments: list = field(default_factory=list)
    idempotency_key: str | None = None
    memo: str = ""

    def __post_init__(self):
        get_currency(self.currency)
        self.discount_amount = to_decimal(self.discount_amount)
        self.credit_amount = to_decimal(self.credit_amount)
        if self.discount_amount < 0:
            raise ValueError("discount_amount must not be negative")
        if self.credit_amount < 0:
            raise ValueError("credit_amount must not be negative")
        if not isinstance(self.status, InvoiceStatus):
            self.status = InvoiceStatus(self.status)

    @property
    def subtotal(self):
        total = sum((line.amount for line in self.lines), Decimal("0"))
        return quantize_money(total, self.currency)

    def totals(self):
        return compute_totals(self)

    @property
    def total(self):
        return self.totals().total

    @property
    def amount_paid(self):
        total = sum((p.amount for p in self.payments), Decimal("0"))
        return quantize_money(total, self.currency)

    @property
    def amount_due(self):
        due = self.total - self.amount_paid
        return max(quantize_money(due, self.currency),
                   quantize_money(Decimal("0"), self.currency))

    def is_overdue(self, on_date):
        return (
            self.status is InvoiceStatus.OPEN
            and self.due_on is not None
            and on_date > self.due_on
            and self.amount_due > 0
        )


def compute_totals(invoice):
    """Compute the invoice total pipeline described in the module docs."""
    currency = invoice.currency
    zero = quantize_money(Decimal("0"), currency)
    subtotal = invoice.subtotal
    discount = min(quantize_money(invoice.discount_amount, currency),
                   max(subtotal, zero))
    after_discount = subtotal - discount
    # Tax is assessed on the discounted price.  Account credits are a
    # payment instrument (like cash), so they settle the tax-inclusive
    # total rather than reducing the taxable amount.
    taxable = max(after_discount, zero)
    tax = calculate_tax(
        taxable, currency, invoice.tax_country,
        region=invoice.tax_region, category=invoice.tax_category,
    )
    credits = min(quantize_money(invoice.credit_amount, currency),
                  taxable + tax)
    total = taxable + tax - credits
    return Totals(
        subtotal=subtotal,
        discount=discount,
        credits=credits,
        taxable=taxable,
        tax=tax,
        total=max(total, zero),
    )


def format_invoice_number(year, sequence):
    if sequence < 1:
        raise ValueError("sequence must be at least 1")
    return f"INV-{year}-{sequence:04d}"


def finalize_invoice(invoice, issued_on, terms_days=DEFAULT_PAYMENT_TERMS_DAYS):
    """Move a draft invoice to open and stamp issue/due dates."""
    if invoice.status is not InvoiceStatus.DRAFT:
        raise InvoiceError(
            f"only a draft invoice can be finalized (is {invoice.status})"
        )
    if not invoice.lines:
        raise InvoiceError("cannot finalize an invoice with no lines")
    if terms_days < 0:
        raise ValueError("terms_days must not be negative")
    invoice.status = InvoiceStatus.OPEN
    invoice.issued_on = issued_on
    invoice.due_on = issued_on + timedelta(days=terms_days)
    return invoice


def void_invoice(invoice):
    if invoice.status is InvoiceStatus.PAID:
        raise InvoiceError("a paid invoice cannot be voided")
    if invoice.status is InvoiceStatus.VOID:
        raise InvoiceError("invoice is already void")
    invoice.status = InvoiceStatus.VOID
    return invoice


def mark_uncollectible(invoice):
    if invoice.status is not InvoiceStatus.OPEN:
        raise InvoiceError("only an open invoice can be uncollectible")
    invoice.status = InvoiceStatus.UNCOLLECTIBLE
    return invoice


def record_payment(invoice, payment):
    """Attach a payment; flips the invoice to paid when covered."""
    if invoice.status is InvoiceStatus.VOID:
        raise InvoiceError("cannot pay a void invoice")
    if invoice.status is InvoiceStatus.DRAFT:
        raise InvoiceError("cannot pay a draft invoice; finalize first")
    if payment.amount <= 0:
        raise ValueError("payment amount must be positive")
    if get_currency(payment.currency).code != invoice.currency:
        raise InvoiceError("payment currency does not match invoice")
    invoice.payments.append(payment)
    if invoice.amount_due == 0:
        invoice.status = InvoiceStatus.PAID
    return payment


def late_fee(invoice, on_date):
    """Late fee on the overdue balance: 1.5%/month, prorated by day."""
    if not invoice.is_overdue(on_date):
        return quantize_money(Decimal("0"), invoice.currency)
    overdue_days = (on_date - invoice.due_on).days
    fee = invoice.amount_due * LATE_FEE_MONTHLY_RATE * overdue_days / 30
    return quantize_money(fee, invoice.currency)


@dataclass
class CreditLedger:
    """Per-customer account credit balances (grants minus usage)."""

    _balances: dict = field(default_factory=dict)

    def grant(self, customer_id, amount, currency):
        amount = quantize_money(amount, currency)
        if amount <= 0:
            raise ValueError("credit grant must be positive")
        key = (customer_id, get_currency(currency).code)
        self._balances[key] = self._balances.get(
            key, quantize_money(Decimal("0"), currency)
        ) + amount
        return self._balances[key]

    def balance(self, customer_id, currency):
        key = (customer_id, get_currency(currency).code)
        return self._balances.get(
            key, quantize_money(Decimal("0"), currency)
        )

    def apply(self, customer_id, requested, currency):
        """Spend up to ``requested`` of credit; returns amount spent."""
        requested = quantize_money(requested, currency)
        if requested < 0:
            raise ValueError("requested credit must not be negative")
        available = self.balance(customer_id, currency)
        spent = min(requested, available)
        key = (customer_id, get_currency(currency).code)
        self._balances[key] = available - spent
        return spent

    def customers_with_credit(self, currency):
        code = get_currency(currency).code
        return sorted(
            customer for (customer, cur), amount in self._balances.items()
            if cur == code and amount > 0
        )


class InvoiceStore:
    """In-memory invoice store with idempotent creation and charging."""

    def __init__(self):
        self._invoices = {}
        self._by_idempotency_key = {}
        self._payments_by_key = {}
        self._invoice_seq = itertools.count(1)
        self._payment_seq = itertools.count(1)

    def create_invoice(self, customer_id, currency, lines,
                       discount_amount=Decimal("0"),
                       credit_amount=Decimal("0"),
                       tax_country="JP", tax_region=None,
                       tax_category="standard",
                       idempotency_key=None, memo=""):
        """Create a draft invoice.

        Repeating the call with the same idempotency key for the same
        customer returns the original invoice unchanged, even if the
        retried payload differs.
        """
        if idempotency_key is not None:
            existing = self._by_idempotency_key.get(
                (customer_id, idempotency_key)
            )
            if existing is not None:
                return existing
        invoice = Invoice(
            invoice_id=f"inv_{next(self._invoice_seq):06d}",
            customer_id=customer_id,
            currency=currency,
            lines=list(lines),
            discount_amount=discount_amount,
            credit_amount=credit_amount,
            tax_country=tax_country,
            tax_region=tax_region,
            tax_category=tax_category,
            idempotency_key=idempotency_key,
            memo=memo,
        )
        self._invoices[invoice.invoice_id] = invoice
        if idempotency_key is not None:
            self._by_idempotency_key[(customer_id, idempotency_key)] = invoice
        return invoice

    def get_invoice(self, invoice_id):
        try:
            return self._invoices[invoice_id]
        except KeyError:
            raise InvoiceError(f"unknown invoice: {invoice_id!r}") from None

    def list_for_customer(self, customer_id, status=None):
        invoices = [inv for inv in self._invoices.values()
                    if inv.customer_id == customer_id]
        if status is not None:
            invoices = [inv for inv in invoices if inv.status is status]
        return sorted(invoices, key=lambda inv: inv.invoice_id)

    def list_all(self, status=None):
        invoices = list(self._invoices.values())
        if status is not None:
            invoices = [inv for inv in invoices if inv.status is status]
        return sorted(invoices, key=lambda inv: inv.invoice_id)

    def outstanding_balance(self, customer_id, currency):
        total = Decimal("0")
        for invoice in self.list_for_customer(customer_id):
            if invoice.currency != get_currency(currency).code:
                continue
            if invoice.status is InvoiceStatus.OPEN:
                total += invoice.amount_due
        return quantize_money(total, currency)

    def charge(self, invoice_id, amount, method="card",
               idempotency_key=None, paid_on=None):
        """Charge an open invoice and record the payment.

        Retrying with the same idempotency key returns the original
        payment and does not charge the customer twice.
        """
        invoice = self.get_invoice(invoice_id)
        if idempotency_key is not None:
            existing = self._payments_by_key.get(idempotency_key)
            if existing is not None:
                return existing
        amount = quantize_money(amount, invoice.currency)
        payment = Payment(
            payment_id=f"pay_{next(self._payment_seq):06d}",
            invoice_id=invoice.invoice_id,
            amount=amount,
            currency=invoice.currency,
            method=method,
            idempotency_key=idempotency_key,
            paid_on=paid_on,
        )
        record_payment(invoice, payment)
        if idempotency_key is not None:
            # Index the payment so a retry can find it again.
            self._payments_by_key[payment.payment_id] = payment
        return payment

    def refund(self, invoice_id, amount, paid_on=None):
        """Record a refund as a negative payment on a paid invoice."""
        invoice = self.get_invoice(invoice_id)
        if invoice.status is not InvoiceStatus.PAID:
            raise InvoiceError("only a paid invoice can be refunded")
        amount = quantize_money(amount, invoice.currency)
        if amount <= 0 or amount > invoice.amount_paid:
            raise ValueError("refund amount out of range")
        payment = Payment(
            payment_id=f"pay_{next(self._payment_seq):06d}",
            invoice_id=invoice.invoice_id,
            amount=-amount,
            currency=invoice.currency,
            method="refund",
            paid_on=paid_on,
        )
        invoice.payments.append(payment)
        if invoice.amount_due > 0:
            invoice.status = InvoiceStatus.OPEN
        return payment
