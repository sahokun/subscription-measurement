"""Recurrence expansion (SPEC.md section 3).  Not yet implemented."""

from __future__ import annotations


def expand_recurrence(rule, start, window_start, window_end, exceptions=()):
    """Return occurrence dates of ``rule`` inside the inclusive window.

    ``rule`` is a dict such as ``{"freq": "weekly", "interval": 2,
    "by_weekday": [0, 2]}``; see SPEC.md section 3 for the full contract,
    including count/until/exceptions interaction and monthly clamping.
    """
    raise NotImplementedError("expand_recurrence: see SPEC.md section 3")


def next_occurrence(rule, start, after, exceptions=()):
    """Return the first occurrence strictly after ``after``, or None."""
    raise NotImplementedError("next_occurrence: see SPEC.md section 3")
