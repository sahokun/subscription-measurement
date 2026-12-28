"""Idempotent import of task documents into a scheduler (SPEC.md 6)."""

from __future__ import annotations


def import_tasks(scheduler, payload, mode="skip"):
    """Merge ``payload`` (a v1 or v2 document) into ``scheduler``.

    Returns a report dict with created / updated / skipped /
    dependencies_added counts.  The import is atomic: on any error the
    scheduler is left exactly as it was.  See SPEC.md section 6.
    """
    raise NotImplementedError("import_tasks: see SPEC.md section 6")
