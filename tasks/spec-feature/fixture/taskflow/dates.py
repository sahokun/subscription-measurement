"""Date helpers shared by the taskflow package.

All dates in taskflow are plain ``datetime.date`` values.  Datetimes are
rejected everywhere a date is expected: silently dropping a time-of-day
component caused scheduling bugs in the past, so callers must convert
explicitly.  ISO strings must use the strict ``YYYY-MM-DD`` form.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta

_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def parse_date(value, field="date"):
    """Return ``value`` as a date, accepting a date or strict ISO string.

    Raises ValueError for datetimes, malformed strings, impossible dates
    such as 2026-02-30, and any other type.
    """
    if isinstance(value, datetime):
        raise ValueError(f"{field} must be a date, not a datetime")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        if not _ISO_RE.match(value):
            raise ValueError(f"{field} must be in YYYY-MM-DD form: {value!r}")
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{field} is not a real date: {value!r}") from None
    raise ValueError(f"{field} must be a date or ISO date string")


def parse_optional_date(value, field="date"):
    """Like :func:`parse_date` but passes ``None`` through."""
    if value is None:
        return None
    return parse_date(value, field)


def format_date(value):
    """Format a date (or None) for storage."""
    if value is None:
        return None
    return parse_date(value).isoformat()


def is_leap_year(year):
    return calendar.isleap(year)


def month_end(year, month):
    """Return the last day of the given month as a date."""
    if not 1 <= month <= 12:
        raise ValueError(f"month out of range: {month!r}")
    return date(year, month, calendar.monthrange(year, month)[1])


def days_in_month(year, month):
    if not 1 <= month <= 12:
        raise ValueError(f"month out of range: {month!r}")
    return calendar.monthrange(year, month)[1]


def clamp_day(year, month, day):
    """Return date(year, month, day) with day clamped to the month end.

    ``day == -1`` means the last day of the month.  Other negative days
    and day 0 are rejected.
    """
    if isinstance(day, bool) or not isinstance(day, int):
        raise ValueError(f"day must be an int: {day!r}")
    last = days_in_month(year, month)
    if day == -1:
        return date(year, month, last)
    if day < 1 or day > 31:
        raise ValueError(f"day out of range: {day!r}")
    return date(year, month, min(day, last))


def add_months(year, month, offset):
    """Return (year, month) shifted by ``offset`` months (may be negative)."""
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ValueError(f"offset must be an int: {offset!r}")
    total = (year * 12 + (month - 1)) + offset
    new_year, month_index = divmod(total, 12)
    if new_year < 1 or new_year > 9999:
        raise ValueError("resulting year out of range")
    return new_year, month_index + 1


def add_months_clamped(value, months):
    """Shift a date by whole months, clamping the day to the month end.

    2026-01-31 + 1 month is 2026-02-28.  Note this is a one-shot shift:
    applying it twice drifts (Jan 31 -> Feb 28 -> Mar 28).  Code that
    needs a stable monthly anchor must recompute from the anchor each
    time instead of chaining this helper.
    """
    value = parse_date(value)
    year, month = add_months(value.year, value.month, months)
    return clamp_day(year, month, value.day)


def monday_of_week(value):
    """Return the Monday of the week containing ``value``."""
    value = parse_date(value)
    return value - timedelta(days=value.weekday())


def iter_days(start, end):
    """Yield every date from start to end inclusive (empty if start > end)."""
    current = parse_date(start, "start")
    end = parse_date(end, "end")
    while current <= end:
        yield current
        current += timedelta(days=1)


def validate_int(value, field, minimum=None, maximum=None):
    """Validate a genuine int (bools are not ints for our purposes)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an int: {value!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} must be >= {minimum}: {value!r}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{field} must be <= {maximum}: {value!r}")
    return value
