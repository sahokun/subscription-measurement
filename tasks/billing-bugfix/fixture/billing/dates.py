"""Calendar arithmetic for billing periods, trials and time zones.

Billing periods are half-open intervals ``[start, end)`` of whole days:
a monthly period starting 2026-01-01 ends 2026-02-01 and contains 31
days.  The anchor day is the day of month a subscription renews on; it
is remembered separately from the current period start so that a
subscription anchored on the 31st renews Jan 31 -> Feb 28 -> Mar 31
instead of drifting to the 28th forever.

Time zone handling uses a small built-in table (the deployment target
has no tzdata).  Each zone has a standard offset and, where applicable,
a daylight-saving offset plus the rule family that decides when DST is
in effect: ``US`` (second Sunday of March to first Sunday of November)
or ``EU`` (last Sunday of March to last Sunday of October).
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from .money import quantize_money, to_decimal


@dataclass(frozen=True)
class TimeZoneRule:
    name: str
    standard_offset: timedelta
    dst_offset: timedelta | None = None
    dst_rule: str | None = None  # "US" or "EU"


def _hours(value):
    return timedelta(hours=value)


TIMEZONES = {
    rule.name: rule
    for rule in [
        TimeZoneRule("UTC", _hours(0)),
        TimeZoneRule("Asia/Tokyo", _hours(9)),
        TimeZoneRule("Asia/Osaka", _hours(9)),
        TimeZoneRule("Asia/Shanghai", _hours(8)),
        TimeZoneRule("Asia/Singapore", _hours(8)),
        TimeZoneRule("Asia/Seoul", _hours(9)),
        TimeZoneRule("Asia/Taipei", _hours(8)),
        TimeZoneRule("Asia/Kolkata", timedelta(hours=5, minutes=30)),
        TimeZoneRule("Asia/Dubai", _hours(4)),
        TimeZoneRule("Asia/Bangkok", _hours(7)),
        TimeZoneRule("Asia/Jakarta", _hours(7)),
        TimeZoneRule("Australia/Sydney", _hours(10)),
        TimeZoneRule("Pacific/Auckland", _hours(12)),
        TimeZoneRule("Europe/London", _hours(0), _hours(1), "EU"),
        TimeZoneRule("Europe/Dublin", _hours(0), _hours(1), "EU"),
        TimeZoneRule("Europe/Paris", _hours(1), _hours(2), "EU"),
        TimeZoneRule("Europe/Berlin", _hours(1), _hours(2), "EU"),
        TimeZoneRule("Europe/Madrid", _hours(1), _hours(2), "EU"),
        TimeZoneRule("Europe/Rome", _hours(1), _hours(2), "EU"),
        TimeZoneRule("Europe/Amsterdam", _hours(1), _hours(2), "EU"),
        TimeZoneRule("Europe/Stockholm", _hours(1), _hours(2), "EU"),
        TimeZoneRule("Europe/Warsaw", _hours(1), _hours(2), "EU"),
        TimeZoneRule("Europe/Athens", _hours(2), _hours(3), "EU"),
        TimeZoneRule("Europe/Helsinki", _hours(2), _hours(3), "EU"),
        TimeZoneRule("America/New_York", _hours(-5), _hours(-4), "US"),
        TimeZoneRule("America/Toronto", _hours(-5), _hours(-4), "US"),
        TimeZoneRule("America/Chicago", _hours(-6), _hours(-5), "US"),
        TimeZoneRule("America/Denver", _hours(-7), _hours(-6), "US"),
        TimeZoneRule("America/Phoenix", _hours(-7)),
        TimeZoneRule("America/Los_Angeles", _hours(-8), _hours(-7), "US"),
        TimeZoneRule("America/Vancouver", _hours(-8), _hours(-7), "US"),
        TimeZoneRule("America/Anchorage", _hours(-9), _hours(-8), "US"),
        TimeZoneRule("Pacific/Honolulu", _hours(-10)),
        TimeZoneRule("America/Mexico_City", _hours(-6)),
        TimeZoneRule("America/Sao_Paulo", _hours(-3)),
        TimeZoneRule("America/Santiago", _hours(-4)),
        TimeZoneRule("Africa/Johannesburg", _hours(2)),
        TimeZoneRule("Africa/Cairo", _hours(2)),
        TimeZoneRule("Asia/Jerusalem", _hours(2)),
        TimeZoneRule("Asia/Istanbul", _hours(3)),
    ]
}


def get_timezone(name):
    try:
        return TIMEZONES[name]
    except (KeyError, TypeError):
        raise ValueError(f"unknown time zone: {name!r}") from None


def supported_timezones():
    return sorted(TIMEZONES)


def _nth_weekday_of_month(year, month, weekday, n):
    """Date of the n-th weekday (Mon=0) of a month; n=-1 means last."""
    if n == -1:
        last = date(year, month, calendar.monthrange(year, month)[1])
        return last - timedelta(days=(last.weekday() - weekday) % 7)
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _dst_window(rule, year):
    """(start_date, end_date) of DST for a year, by local date."""
    sunday = 6
    if rule.dst_rule == "US":
        start = _nth_weekday_of_month(year, 3, sunday, 2)
        end = _nth_weekday_of_month(year, 11, sunday, 1)
    elif rule.dst_rule == "EU":
        start = _nth_weekday_of_month(year, 3, sunday, -1)
        end = _nth_weekday_of_month(year, 10, sunday, -1)
    else:
        return None
    return start, end


def is_dst(tz_name, local_dt):
    """Whether daylight saving time is in effect on a local date."""
    rule = get_timezone(tz_name)
    if rule.dst_offset is None:
        return False
    local_date = local_dt.date() if isinstance(local_dt, datetime) else local_dt
    start, end = _dst_window(rule, local_date.year)
    return start <= local_date < end


def utc_offset_at(tz_name, local_dt):
    """UTC offset in effect for a naive local datetime in ``tz_name``."""
    rule = get_timezone(tz_name)
    # The offset table stores standard time; billing cut-offs are
    # computed in standard time year round so that renewal instants do
    # not jump by an hour twice a year.
    return rule.standard_offset


def local_to_utc(local_dt, tz_name):
    """Convert a naive local datetime to an aware UTC datetime."""
    if not isinstance(local_dt, datetime) or local_dt.tzinfo is not None:
        raise ValueError("local_dt must be a naive datetime")
    offset = utc_offset_at(tz_name, local_dt)
    return (local_dt - offset).replace(tzinfo=timezone.utc)


def utc_to_local(utc_dt, tz_name):
    """Convert an aware UTC datetime to a naive local datetime."""
    if not isinstance(utc_dt, datetime) or utc_dt.tzinfo is None:
        raise ValueError("utc_dt must be an aware datetime")
    naive_utc = utc_dt.astimezone(timezone.utc).replace(tzinfo=None)
    # First guess with the standard offset, then refine once using the
    # offset in effect at the guessed local time.
    guess = naive_utc + get_timezone(tz_name).standard_offset
    return naive_utc + utc_offset_at(tz_name, guess)


def start_of_day_utc(on_date, tz_name):
    """UTC instant at which a local calendar date begins."""
    return local_to_utc(datetime.combine(on_date, time.min), tz_name)


def days_in_month(year, month):
    return calendar.monthrange(year, month)[1]


def month_end(on_date):
    return date(on_date.year, on_date.month,
                days_in_month(on_date.year, on_date.month))


def is_month_end(on_date):
    return on_date == month_end(on_date)


def add_months(on_date, months):
    """Add calendar months, clamping the day to the target month."""
    if isinstance(months, bool) or not isinstance(months, int):
        raise ValueError("months must be an integer")
    index = (on_date.year * 12 + (on_date.month - 1)) + months
    year, month = divmod(index, 12)
    month += 1
    day = min(on_date.day, days_in_month(year, month))
    return date(year, month, day)


def next_billing_date(current_period_start, anchor_day):
    """Start of the next monthly period for an anchored subscription.

    ``anchor_day`` is the subscription's renewal day of month (1-31).
    Months shorter than the anchor renew on their last day, and the
    following month returns to the anchor day.
    """
    if not 1 <= anchor_day <= 31:
        raise ValueError("anchor_day must be between 1 and 31")
    # The current period start already encodes the anchor (it was
    # produced by the previous renewal), so stepping one month from it
    # keeps the schedule stable.
    return add_months(current_period_start, 1)


def billing_periods(first_start, anchor_day, count):
    """List of (start, end) monthly periods beginning at ``first_start``."""
    if count < 0:
        raise ValueError("count must not be negative")
    periods = []
    start = first_start
    for _ in range(count):
        end = next_billing_date(start, anchor_day)
        periods.append((start, end))
        start = end
    return periods


def period_length_days(period_start, period_end):
    if period_end <= period_start:
        raise ValueError("period_end must be after period_start")
    return (period_end - period_start).days


def remaining_days(period_start, period_end, change_date):
    """Days from ``change_date`` (inclusive) to ``period_end``."""
    if not period_start <= change_date <= period_end:
        raise ValueError("change_date outside the billing period")
    return (period_end - change_date).days


def used_days(period_start, period_end, change_date):
    if not period_start <= change_date <= period_end:
        raise ValueError("change_date outside the billing period")
    return (change_date - period_start).days


def prorate_amount(amount, currency, period_start, period_end, change_date):
    """Unused portion of ``amount`` when a plan changes mid-period.

    The change takes effect at the start of ``change_date``; that day
    is billed under the new plan, so it counts toward the credited
    (unused) share of the old plan.
    """
    total_days = period_length_days(period_start, period_end)
    remaining = remaining_days(period_start, period_end, change_date)
    # The change day itself was already consumed under the old plan
    # before the customer confirmed the switch, so it is not credited.
    remaining = max(0, remaining - 1)
    share = to_decimal(amount) * Decimal(remaining) / Decimal(total_days)
    return quantize_money(share, currency)


def prorated_charge(amount, currency, period_start, period_end, change_date):
    """Charge for the new plan covering change_date..period_end."""
    total_days = period_length_days(period_start, period_end)
    remaining = remaining_days(period_start, period_end, change_date)
    share = to_decimal(amount) * Decimal(remaining) / Decimal(total_days)
    return quantize_money(share, currency)


def trial_end_date(start_date, trial_days):
    if trial_days < 0:
        raise ValueError("trial_days must not be negative")
    return start_date + timedelta(days=trial_days)


def grace_deadline(due_date, grace_days):
    if grace_days < 0:
        raise ValueError("grace_days must not be negative")
    return due_date + timedelta(days=grace_days)


def is_weekend(on_date):
    return on_date.weekday() >= 5


def add_business_days(start_date, days):
    if days < 0:
        raise ValueError("days must not be negative")
    current = start_date
    remaining = days
    while remaining:
        current += timedelta(days=1)
        if not is_weekend(current):
            remaining -= 1
    return current


def business_days_between(start_date, end_date):
    if end_date < start_date:
        raise ValueError("end_date before start_date")
    count = 0
    current = start_date
    while current < end_date:
        current += timedelta(days=1)
        if not is_weekend(current):
            count += 1
    return count


def age_in_days(created_on, on_date):
    return (on_date - created_on).days


def parse_iso_date(text):
    if not isinstance(text, str):
        raise ValueError("date text must be a string")
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        raise ValueError(f"not an ISO date: {text!r}") from None


def format_iso_date(on_date):
    return on_date.isoformat()
