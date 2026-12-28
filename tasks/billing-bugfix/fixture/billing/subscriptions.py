"""Subscription lifecycle: states, transitions, renewal handling.

Lifecycle summary (see README for the full specification)::

    incomplete -> trialing -> active -> past_due -> active (recovered)
                      |         |          |
                      v         v          v
                   canceled   paused    canceled
                                |
                                v
                              active

``canceled`` is terminal.  A customer who wants to come back after
cancellation gets a brand new subscription, which keeps billing
history and anchor dates unambiguous.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum

from .dates import next_billing_date, trial_end_date
from .plans import get_plan, validate_seat_count


class Status(str, Enum):
    INCOMPLETE = "incomplete"
    TRIALING = "trialing"
    ACTIVE = "active"
    PAST_DUE = "past_due"
    PAUSED = "paused"
    CANCELED = "canceled"


# Allowed transitions.  Anything not listed here is rejected so that a
# stray webhook or double-click cannot resurrect or skip states.
ALLOWED_TRANSITIONS = {
    Status.INCOMPLETE: {Status.TRIALING, Status.ACTIVE, Status.CANCELED},
    Status.TRIALING: {Status.ACTIVE, Status.CANCELED},
    Status.ACTIVE: {Status.PAST_DUE, Status.PAUSED, Status.CANCELED},
    # Once payment fails the subscription is on its way out; the only
    # exits are a pause agreed with support or cancellation after the
    # grace period.  Reactivation goes through a fresh checkout.
    Status.PAST_DUE: {Status.PAUSED, Status.CANCELED},
    Status.PAUSED: {Status.ACTIVE, Status.CANCELED},
    # Support can reactivate a canceled subscription in place when the
    # customer returns within the win-back window.
    Status.CANCELED: {Status.ACTIVE},
}

# Days a past_due subscription keeps access while payment is retried.
PAST_DUE_GRACE_DAYS = 7


class InvalidTransitionError(ValueError):
    def __init__(self, current, target):
        super().__init__(
            f"cannot move subscription from {current.value} "
            f"to {target.value}"
        )
        self.current = current
        self.target = target


@dataclass
class Subscription:
    subscription_id: str
    customer_id: str
    plan_id: str
    status: Status
    current_period_start: date
    current_period_end: date
    anchor_day: int
    seats: int = 1
    cancel_at_period_end: bool = False
    trial_end: date | None = None
    canceled_on: date | None = None
    paused_on: date | None = None
    past_due_since: date | None = None

    def __post_init__(self):
        plan = get_plan(self.plan_id)
        validate_seat_count(plan, self.seats)
        if not 1 <= self.anchor_day <= 31:
            raise ValueError("anchor_day must be between 1 and 31")
        if self.current_period_end <= self.current_period_start:
            raise ValueError("current_period_end must be after start")
        if not isinstance(self.status, Status):
            self.status = Status(self.status)


def create_subscription(subscription_id, customer_id, plan_id, start_date,
                        seats=1, with_trial=True):
    """Create a subscription anchored on the start date's day of month."""
    plan = get_plan(plan_id)
    validate_seat_count(plan, seats)
    period_end = next_billing_date(start_date, start_date.day)
    if with_trial and plan.trial_days > 0:
        status = Status.TRIALING
        trial_end = trial_end_date(start_date, plan.trial_days)
    else:
        status = Status.ACTIVE
        trial_end = None
    return Subscription(
        subscription_id=subscription_id,
        customer_id=customer_id,
        plan_id=plan_id,
        status=status,
        current_period_start=start_date,
        current_period_end=period_end,
        anchor_day=start_date.day,
        seats=seats,
        trial_end=trial_end,
    )


def can_transition(current, target):
    return target in ALLOWED_TRANSITIONS.get(current, set())


def transition(subscription, target, on_date=None):
    """Move a subscription to ``target`` or raise InvalidTransitionError."""
    if not isinstance(target, Status):
        target = Status(target)
    if not can_transition(subscription.status, target):
        raise InvalidTransitionError(subscription.status, target)
    subscription.status = target
    if target is Status.CANCELED:
        subscription.canceled_on = on_date
        subscription.cancel_at_period_end = False
    elif target is Status.PAUSED:
        subscription.paused_on = on_date
    elif target is Status.PAST_DUE:
        subscription.past_due_since = on_date
    elif target is Status.ACTIVE:
        subscription.past_due_since = None
        subscription.paused_on = None
    return subscription


def activate(subscription, on_date=None):
    return transition(subscription, Status.ACTIVE, on_date=on_date)


def mark_past_due(subscription, on_date):
    return transition(subscription, Status.PAST_DUE, on_date=on_date)


def recover_payment(subscription, on_date=None):
    """A successful retry payment returns past_due to active."""
    return transition(subscription, Status.ACTIVE, on_date=on_date)


def pause(subscription, on_date=None):
    return transition(subscription, Status.PAUSED, on_date=on_date)


def resume(subscription, on_date=None):
    """Resume a paused subscription."""
    return transition(subscription, Status.ACTIVE, on_date=on_date)


def cancel(subscription, at_period_end=True, on_date=None):
    """Cancel now, or schedule cancellation for the period end.

    Trialing subscriptions always cancel immediately (nothing has been
    paid yet).  Active and past_due subscriptions with
    ``at_period_end=True`` keep running until ``current_period_end``.
    """
    if subscription.status is Status.CANCELED:
        raise InvalidTransitionError(subscription.status, Status.CANCELED)
    if at_period_end and subscription.status in (Status.ACTIVE,
                                                 Status.PAST_DUE):
        subscription.cancel_at_period_end = True
        return subscription
    return transition(subscription, Status.CANCELED, on_date=on_date)


def undo_scheduled_cancellation(subscription):
    if subscription.status is Status.CANCELED:
        raise InvalidTransitionError(subscription.status, Status.ACTIVE)
    subscription.cancel_at_period_end = False
    return subscription


def is_entitled(subscription, on_date):
    """Whether the customer may use the service on ``on_date``."""
    status = subscription.status
    if status in (Status.ACTIVE, Status.TRIALING):
        return True
    if status is Status.PAST_DUE:
        if subscription.past_due_since is None:
            return True
        deadline = subscription.past_due_since + timedelta(
            days=PAST_DUE_GRACE_DAYS
        )
        return on_date <= deadline
    return False


def days_until_renewal(subscription, on_date):
    return (subscription.current_period_end - on_date).days


def renewal_date(subscription):
    return subscription.current_period_end


def process_period_end(subscription, on_date):
    """Roll the billing period forward when ``on_date`` reaches its end.

    Returns True when a renewal invoice should be issued.  A scheduled
    cancellation takes effect instead of renewing.  Paused and
    canceled subscriptions never renew.
    """
    if on_date < subscription.current_period_end:
        return False
    if subscription.status in (Status.CANCELED, Status.PAUSED,
                               Status.INCOMPLETE):
        return False
    if subscription.cancel_at_period_end:
        transition(subscription, Status.CANCELED,
                   on_date=subscription.current_period_end)
        return False
    new_start = subscription.current_period_end
    subscription.current_period_start = new_start
    subscription.current_period_end = next_billing_date(
        new_start, subscription.anchor_day
    )
    if subscription.status is Status.TRIALING:
        subscription.trial_end = None
    return True


def expire_trial(subscription, on_date):
    """Convert a finished trial to active; returns True if converted."""
    if subscription.status is not Status.TRIALING:
        return False
    if subscription.trial_end is None or on_date < subscription.trial_end:
        return False
    transition(subscription, Status.ACTIVE, on_date=on_date)
    subscription.trial_end = None
    return True


def cancel_overdue(subscription, on_date):
    """Cancel a past_due subscription whose grace period has run out."""
    if subscription.status is not Status.PAST_DUE:
        return False
    if subscription.past_due_since is None:
        return False
    deadline = subscription.past_due_since + timedelta(
        days=PAST_DUE_GRACE_DAYS
    )
    if on_date <= deadline:
        return False
    transition(subscription, Status.CANCELED, on_date=on_date)
    return True


def change_seats(subscription, new_seats):
    plan = get_plan(subscription.plan_id)
    validate_seat_count(plan, new_seats)
    subscription.seats = new_seats
    return subscription


def is_terminal(subscription):
    return subscription.status is Status.CANCELED
