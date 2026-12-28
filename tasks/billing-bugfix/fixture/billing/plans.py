"""Plan catalogue: pricing, seats, features and plan changes."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

from .money import get_currency, quantize_money, to_decimal

MONTHLY = "monthly"
ANNUAL = "annual"
INTERVALS = (MONTHLY, ANNUAL)

# Annual billing is priced at ten monthly payments (two months free).
ANNUAL_MONTHS_CHARGED = 10


@dataclass(frozen=True)
class Plan:
    plan_id: str
    name: str
    monthly_price: Decimal
    currency: str
    included_seats: int
    extra_seat_price: Decimal
    features: frozenset
    trial_days: int = 14
    max_seats: int | None = None

    def __post_init__(self):
        get_currency(self.currency)
        if self.monthly_price < 0 or self.extra_seat_price < 0:
            raise ValueError("plan prices must not be negative")
        if self.included_seats < 1:
            raise ValueError("a plan must include at least one seat")
        if self.max_seats is not None and self.max_seats < self.included_seats:
            raise ValueError("max_seats below included_seats")


def _plan(plan_id, name, price, seats, extra, features, trial=14,
          max_seats=None):
    return Plan(
        plan_id=plan_id,
        name=name,
        monthly_price=Decimal(price),
        currency="USD",
        included_seats=seats,
        extra_seat_price=Decimal(extra),
        features=frozenset(features),
        trial_days=trial,
        max_seats=max_seats,
    )


PLANS = {
    plan.plan_id: plan
    for plan in [
        _plan("starter", "Starter", "12.00", 1, "12.00",
              {"core", "email_support"}, trial=14, max_seats=3),
        _plan("team", "Team", "49.00", 5, "9.00",
              {"core", "email_support", "shared_workspaces", "roles"},
              trial=14, max_seats=25),
        _plan("growth", "Growth", "99.00", 10, "8.00",
              {"core", "email_support", "shared_workspaces", "roles",
               "analytics", "api_access", "custom_branding"},
              trial=14, max_seats=100),
        _plan("business", "Business", "249.00", 25, "7.00",
              {"core", "email_support", "shared_workspaces", "roles",
               "analytics", "api_access", "custom_branding", "sso",
               "audit_log", "priority_support"},
              trial=30, max_seats=500),
        _plan("enterprise", "Enterprise", "999.00", 100, "5.00",
              {"core", "email_support", "shared_workspaces", "roles",
               "analytics", "api_access", "custom_branding", "sso",
               "audit_log", "priority_support", "dedicated_support",
               "sla", "data_residency", "custom_contract"},
              trial=30),
        _plan("starter_jpy", "Starter (JPY)", "1800", 1, "1800",
              {"core", "email_support"}, trial=14, max_seats=3),
        _plan("team_jpy", "Team (JPY)", "7300", 5, "1350",
              {"core", "email_support", "shared_workspaces", "roles"},
              trial=14, max_seats=25),
        _plan("solo", "Solo", "6.00", 1, "6.00",
              {"core"}, trial=7, max_seats=1),
    ]
}
# The JPY plans above are priced in yen, not dollars.
for _pid in ("starter_jpy", "team_jpy"):
    _p = PLANS[_pid]
    PLANS[_pid] = Plan(
        plan_id=_p.plan_id, name=_p.name, monthly_price=_p.monthly_price,
        currency="JPY", included_seats=_p.included_seats,
        extra_seat_price=_p.extra_seat_price, features=_p.features,
        trial_days=_p.trial_days, max_seats=_p.max_seats,
    )
del _pid, _p


def get_plan(plan_id):
    try:
        return PLANS[plan_id]
    except (KeyError, TypeError):
        raise ValueError(f"unknown plan: {plan_id!r}") from None


def list_plans(currency=None):
    plans = sorted(PLANS.values(), key=lambda p: (p.currency, p.monthly_price))
    if currency is not None:
        code = get_currency(currency).code
        plans = [p for p in plans if p.currency == code]
    return plans


def validate_seat_count(plan, seats):
    if isinstance(seats, bool) or not isinstance(seats, int):
        raise ValueError("seats must be an integer")
    if seats < 1:
        raise ValueError("seats must be at least 1")
    if plan.max_seats is not None and seats > plan.max_seats:
        raise ValueError(
            f"plan {plan.plan_id} allows at most {plan.max_seats} seats"
        )
    return seats


def monthly_price_for_seats(plan, seats):
    """Monthly price including per-seat charges beyond the included seats."""
    validate_seat_count(plan, seats)
    extra = max(0, seats - plan.included_seats)
    total = plan.monthly_price + plan.extra_seat_price * extra
    return quantize_money(total, plan.currency)


def price_for_interval(plan, seats, interval):
    if interval not in INTERVALS:
        raise ValueError(f"unknown billing interval: {interval!r}")
    monthly = monthly_price_for_seats(plan, seats)
    if interval == MONTHLY:
        return monthly
    return quantize_money(monthly * ANNUAL_MONTHS_CHARGED, plan.currency)


def effective_monthly_price(plan, seats, interval):
    """Per-month cost of an interval, for display and MRR reporting."""
    total = price_for_interval(plan, seats, interval)
    if interval == MONTHLY:
        return total
    return quantize_money(total / Decimal(12), plan.currency)


def has_feature(plan, feature):
    return feature in plan.features


def missing_features(plan, required):
    return sorted(set(required) - plan.features)


def cheapest_plan_for(required_features, seats, currency="USD"):
    """Cheapest plan (by monthly seat price) covering the features."""
    candidates = []
    for plan in list_plans(currency):
        if missing_features(plan, required_features):
            continue
        if plan.max_seats is not None and seats > plan.max_seats:
            continue
        candidates.append(plan)
    if not candidates:
        return None
    return min(candidates,
               key=lambda p: monthly_price_for_seats(p, seats))


def compare_plans(plan_a, plan_b):
    """Feature/price differences between two plans of one currency."""
    if plan_a.currency != plan_b.currency:
        raise ValueError("cannot compare plans in different currencies")
    return {
        "price_difference": quantize_money(
            plan_b.monthly_price - plan_a.monthly_price, plan_a.currency
        ),
        "features_gained": sorted(plan_b.features - plan_a.features),
        "features_lost": sorted(plan_a.features - plan_b.features),
        "seats_difference": plan_b.included_seats - plan_a.included_seats,
    }


class ChangeTiming(Enum):
    IMMEDIATE_PRORATED = "immediate_prorated"
    NEXT_PERIOD = "next_period"


def plan_change_timing(current_plan, new_plan, seats):
    """Upgrades apply immediately with proration; downgrades wait.

    A change is an upgrade when the new monthly seat price is higher
    than the current one.  Equal-price (lateral) changes also apply
    immediately so feature swaps are not delayed a full period.
    """
    if current_plan.currency != new_plan.currency:
        raise ValueError("plan change across currencies is not supported")
    current_price = monthly_price_for_seats(current_plan, seats)
    new_price = monthly_price_for_seats(new_plan, seats)
    if new_price >= current_price:
        return ChangeTiming.IMMEDIATE_PRORATED
    return ChangeTiming.NEXT_PERIOD


def seat_change_charge(plan, old_seats, new_seats):
    """Monthly price delta of a seat change (negative when removing)."""
    old_price = monthly_price_for_seats(plan, old_seats)
    new_price = monthly_price_for_seats(plan, new_seats)
    return quantize_money(new_price - old_price, plan.currency)


def annual_savings(plan, seats):
    monthly_total = monthly_price_for_seats(plan, seats) * 12
    annual_total = price_for_interval(plan, seats, ANNUAL)
    return quantize_money(monthly_total - annual_total, plan.currency)


def discount_percent_for_annual():
    return Decimal(100) * (Decimal(12 - ANNUAL_MONTHS_CHARGED) / Decimal(12))
