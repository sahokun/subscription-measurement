"""Core data model for taskflow."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .dates import parse_date, parse_optional_date, validate_int

STATUSES = ("pending", "completed", "cancelled")
MIN_PRIORITY = 1
MAX_PRIORITY = 5
DEFAULT_PRIORITY = 3


def validate_task_id(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"task id must be a non-empty string: {value!r}")
    return value.strip()


def validate_title(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"title must be a non-empty string: {value!r}")
    return value.strip()


def validate_priority(value):
    return validate_int(value, "priority", MIN_PRIORITY, MAX_PRIORITY)


def validate_status(value):
    if value not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}: {value!r}")
    return value


def normalize_tags(tags):
    """Normalize tags to a tuple: stripped, lower-cased, de-duplicated.

    Order of first appearance is preserved.  A single string is rejected
    (it would otherwise be iterated character by character).
    """
    if tags is None:
        return ()
    if isinstance(tags, str):
        raise ValueError("tags must be an iterable of strings, not a string")
    result = []
    seen = set()
    for tag in tags:
        if not isinstance(tag, str) or not tag.strip():
            raise ValueError(f"tag must be a non-empty string: {tag!r}")
        normalized = tag.strip().lower()
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return tuple(result)


@dataclass
class Task:
    """A single schedulable task.

    ``series_id`` / ``occurrence_date`` identify instances materialized
    from a recurring series; both are None for ordinary tasks.  They are
    stored on the task so a series instance survives a save/load round
    trip, but nothing in the current code creates such instances yet.
    """

    id: str
    title: str
    priority: int = DEFAULT_PRIORITY
    due_date: date | None = None
    tags: tuple = ()
    status: str = "pending"
    created_on: date | None = None
    series_id: str | None = None
    occurrence_date: date | None = None
    # Insertion sequence assigned by Scheduler; not part of identity.
    seq: int = field(default=0, repr=False, compare=False)

    def __post_init__(self):
        self.id = validate_task_id(self.id)
        self.title = validate_title(self.title)
        self.priority = validate_priority(self.priority)
        self.due_date = parse_optional_date(self.due_date, "due_date")
        self.tags = normalize_tags(self.tags)
        self.status = validate_status(self.status)
        if self.created_on is None:
            self.created_on = date.today()
        else:
            self.created_on = parse_date(self.created_on, "created_on")
        if self.series_id is not None:
            self.series_id = validate_task_id(self.series_id)
        self.occurrence_date = parse_optional_date(
            self.occurrence_date, "occurrence_date"
        )

    @property
    def is_pending(self):
        return self.status == "pending"

    @property
    def is_completed(self):
        return self.status == "completed"

    @property
    def is_cancelled(self):
        return self.status == "cancelled"

    def has_tag(self, tag):
        if not isinstance(tag, str):
            return False
        return tag.strip().lower() in self.tags

    def is_overdue(self, on_date):
        on_date = parse_date(on_date, "on_date")
        return (
            self.status == "pending"
            and self.due_date is not None
            and self.due_date < on_date
        )

    def to_v1_dict(self):
        """Serialize in the legacy v1 shape (no dependency/series data)."""
        return {
            "id": self.id,
            "title": self.title,
            "priority": self.priority,
            "due_date": self.due_date.isoformat() if self.due_date else None,
            "tags": list(self.tags),
            "status": self.status,
            "created_on": self.created_on.isoformat(),
        }

    @classmethod
    def from_v1_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError(f"task entry must be an object: {data!r}")
        if "id" not in data or "title" not in data:
            raise ValueError("task entry requires id and title")
        return cls(
            id=data["id"],
            title=data["title"],
            priority=data.get("priority", DEFAULT_PRIORITY),
            due_date=data.get("due_date"),
            tags=data.get("tags", ()),
            status=data.get("status", "pending"),
            # Legacy files may omit created_on.  Fall back deterministically
            # (due date, else the epoch) rather than "today", so loading the
            # same file twice always yields the same tasks.
            created_on=data.get("created_on") or data.get("due_date") or "1970-01-01",
        )
