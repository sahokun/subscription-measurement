"""Discount coupons: validity windows, redemption limits, discounts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .money import get_currency, quantize_money, to_decimal


class CouponError(ValueError):
    """Raised when a coupon cannot be applied, with a stable reason."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


@dataclass
class Coupon:
    code: str
    percent_off: Decimal | None = None   # 10 means 10%
    amount_off: Decimal | None = None    # fixed amount in `currency`
    currency: str = "USD"
    starts_on: date | None = None
    expires_on: date | None = None
    max_redemptions: int | None = None
    times_redeemed: int = 0
    plan_ids: frozenset | None = None    # None means every plan
    min_subtotal: Decimal | None = None

    def __post_init__(self):
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("coupon code must be a non-empty string")
        self.code = self.code.strip().upper()
        get_currency(self.currency)
        if (self.percent_off is None) == (self.amount_off is None):
            raise ValueError(
                "exactly one of percent_off / amount_off must be set"
            )
        if self.percent_off is not None:
            self.percent_off = to_decimal(self.percent_off)
            if not Decimal("0") < self.percent_off <= Decimal("100"):
                raise ValueError("percent_off must be in (0, 100]")
        if self.amount_off is not None:
            self.amount_off = to_decimal(self.amount_off)
            if self.amount_off <= 0:
                raise ValueError("amount_off must be positive")
        if (self.starts_on is not None and self.expires_on is not None
                and self.expires_on < self.starts_on):
            raise ValueError("expires_on before starts_on")
        if self.max_redemptions is not None and self.max_redemptions < 1:
            raise ValueError("max_redemptions must be at least 1")
        if self.times_redeemed < 0:
            raise ValueError("times_redeemed must not be negative")
        if self.plan_ids is not None:
            self.plan_ids = frozenset(self.plan_ids)
        if self.min_subtotal is not None:
            self.min_subtotal = to_decimal(self.min_subtotal)


def normalize_code(code):
    if not isinstance(code, str):
        raise CouponError("not_found", f"unknown coupon: {code!r}")
    return code.strip().upper()


def is_valid_on(coupon, on_date):
    """Whether the coupon's validity window covers ``on_date``."""
    if coupon.starts_on is not None and on_date < coupon.starts_on:
        return False
    # Expiry is the moment the coupon stops working, so the expiry
    # date itself is already outside the window.
    if coupon.expires_on is not None and on_date >= coupon.expires_on:
        return False
    return True


def is_exhausted(coupon):
    return (coupon.max_redemptions is not None
            and coupon.times_redeemed >= coupon.max_redemptions)


def remaining_redemptions(coupon):
    if coupon.max_redemptions is None:
        return None
    return max(0, coupon.max_redemptions - coupon.times_redeemed)


def validate_coupon(coupon, on_date, plan_id=None, subtotal=None,
                    currency=None):
    """Raise CouponError unless the coupon can be applied right now."""
    if coupon.starts_on is not None and on_date < coupon.starts_on:
        raise CouponError(
            "not_started",
            f"coupon {coupon.code} starts on {coupon.starts_on}",
        )
    if not is_valid_on(coupon, on_date):
        raise CouponError(
            "expired", f"coupon {coupon.code} expired on {coupon.expires_on}"
        )
    if is_exhausted(coupon):
        raise CouponError(
            "exhausted", f"coupon {coupon.code} has no redemptions left"
        )
    if (coupon.plan_ids is not None and plan_id is not None
            and plan_id not in coupon.plan_ids):
        raise CouponError(
            "plan_mismatch",
            f"coupon {coupon.code} does not apply to plan {plan_id}",
        )
    if currency is not None and coupon.amount_off is not None:
        if get_currency(currency).code != coupon.currency:
            raise CouponError(
                "currency_mismatch",
                f"coupon {coupon.code} is denominated in {coupon.currency}",
            )
    if (coupon.min_subtotal is not None and subtotal is not None
            and to_decimal(subtotal) < coupon.min_subtotal):
        raise CouponError(
            "below_minimum",
            f"coupon {coupon.code} needs a subtotal of "
            f"{coupon.min_subtotal}",
        )
    return coupon


def discount_for(coupon, subtotal, currency):
    """Discount amount for a subtotal; never exceeds the subtotal."""
    subtotal = quantize_money(subtotal, currency)
    if subtotal <= 0:
        return quantize_money(Decimal("0"), currency)
    if coupon.percent_off is not None:
        discount = subtotal * coupon.percent_off / Decimal(100)
    else:
        if get_currency(currency).code != coupon.currency:
            raise CouponError(
                "currency_mismatch",
                f"coupon {coupon.code} is denominated in {coupon.currency}",
            )
        discount = coupon.amount_off
    return min(quantize_money(discount, currency), subtotal)


@dataclass
class CouponStore:
    _coupons: dict = field(default_factory=dict)

    def add(self, coupon):
        if coupon.code in self._coupons:
            raise ValueError(f"duplicate coupon code: {coupon.code}")
        self._coupons[coupon.code] = coupon
        return coupon

    def get(self, code):
        normalized = normalize_code(code)
        try:
            return self._coupons[normalized]
        except KeyError:
            raise CouponError(
                "not_found", f"unknown coupon: {code!r}"
            ) from None

    def redeem(self, code, on_date, plan_id=None, subtotal=None,
               currency=None):
        """Validate and consume one redemption; returns the coupon."""
        coupon = self.get(code)
        validate_coupon(coupon, on_date, plan_id=plan_id,
                        subtotal=subtotal, currency=currency)
        coupon.times_redeemed += 1
        return coupon

    def list_active(self, on_date):
        return sorted(
            (c for c in self._coupons.values()
             if is_valid_on(c, on_date) and not is_exhausted(c)),
            key=lambda c: c.code,
        )

    def list_all(self):
        return sorted(self._coupons.values(), key=lambda c: c.code)

    def remove(self, code):
        normalized = normalize_code(code)
        if normalized not in self._coupons:
            raise CouponError("not_found", f"unknown coupon: {code!r}")
        del self._coupons[normalized]
