"""Minimal cron next-run calculator."""


def next_run(expr, after):
    """Return the earliest datetime strictly after `after` matching `expr`.

    expr is a 5-field cron expression: minute hour day month weekday.
    Supports *, single values, ranges, steps, and comma lists.
    Day/weekday use OR semantics when both are restricted.
    Raises ValueError on malformed expressions or no match within ~5 years.
    """
    raise NotImplementedError
