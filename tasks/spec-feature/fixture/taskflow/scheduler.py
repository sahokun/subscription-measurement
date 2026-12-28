"""In-memory task scheduler.

Existing behaviour (add / complete / cancel / query / v1 serialization)
is implemented and must keep working.  The dependency, aging, recurring
series and v2 serialization entry points at the bottom are stubs for the
feature work described in SPEC.md.
"""

from __future__ import annotations

from datetime import timedelta

from .dates import add_months_clamped, parse_date, validate_int
from .models import Task, validate_status


class Scheduler:
    """An ordered collection of tasks keyed by id.

    Tasks keep insertion order.  ``seq`` numbers are assigned on insert,
    start at 1, increase monotonically and are never reused, even after
    deletions; several orderings in SPEC.md rely on that stability.
    """

    def __init__(self, tasks=()):
        self._tasks = {}
        self._next_seq = 1
        # task id -> set of task ids it depends on.  Populated by the
        # dependency feature; empty for now.
        self._dependencies = {}
        for task in tasks:
            self.add_task(task)

    # ------------------------------------------------------------------
    # basic collection protocol
    # ------------------------------------------------------------------
    def __len__(self):
        return len(self._tasks)

    def __contains__(self, task_id):
        return task_id in self._tasks

    def __iter__(self):
        return iter(self.list_tasks())

    def add_task(self, task):
        if not isinstance(task, Task):
            raise ValueError(f"expected a Task: {task!r}")
        if task.id in self._tasks:
            raise ValueError(f"duplicate task id: {task.id!r}")
        task.seq = self._next_seq
        self._next_seq += 1
        self._tasks[task.id] = task
        self._dependencies.setdefault(task.id, set())
        return task

    def create_task(self, task_id, title, **kwargs):
        return self.add_task(Task(id=task_id, title=title, **kwargs))

    def get_task(self, task_id):
        try:
            return self._tasks[task_id]
        except KeyError:
            raise KeyError(task_id) from None

    def find_task(self, task_id):
        """Return the task or None (never raises for a missing id)."""
        return self._tasks.get(task_id)

    def task_ids(self):
        return [task.id for task in self.list_tasks()]

    def list_tasks(self, status=None, tag=None):
        """Tasks in insertion order, optionally filtered."""
        if status is not None:
            validate_status(status)
        result = []
        for task in sorted(self._tasks.values(), key=lambda t: t.seq):
            if status is not None and task.status != status:
                continue
            if tag is not None and not task.has_tag(tag):
                continue
            result.append(task)
        return result

    def delete_task(self, task_id):
        task = self.get_task(task_id)
        del self._tasks[task_id]
        self._dependencies.pop(task_id, None)
        for deps in self._dependencies.values():
            deps.discard(task_id)
        return task

    # ------------------------------------------------------------------
    # status transitions
    # ------------------------------------------------------------------
    def complete_task(self, task_id):
        task = self.get_task(task_id)
        if task.status == "completed":
            return task
        if task.status == "cancelled":
            raise ValueError(f"cannot complete a cancelled task: {task_id!r}")
        task.status = "completed"
        return task

    def cancel_task(self, task_id):
        task = self.get_task(task_id)
        if task.status == "cancelled":
            return task
        if task.status == "completed":
            raise ValueError(f"cannot cancel a completed task: {task_id!r}")
        task.status = "cancelled"
        return task

    def reopen_task(self, task_id):
        task = self.get_task(task_id)
        task.status = "pending"
        return task

    # ------------------------------------------------------------------
    # rescheduling
    # ------------------------------------------------------------------
    def _require_pending_with_due(self, task_id):
        task = self.get_task(task_id)
        if task.status != "pending":
            raise ValueError(f"task is not pending: {task_id!r}")
        if task.due_date is None:
            raise ValueError(f"task has no due date: {task_id!r}")
        return task

    def postpone(self, task_id, days):
        """Move a pending task's due date by ``days`` (may be negative)."""
        validate_int(days, "days")
        task = self._require_pending_with_due(task_id)
        task.due_date = task.due_date + timedelta(days=days)
        return task

    def postpone_months(self, task_id, months):
        """Move a due date by whole months, clamping to the month end."""
        validate_int(months, "months")
        task = self._require_pending_with_due(task_id)
        task.due_date = add_months_clamped(task.due_date, months)
        return task

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def due_between(self, start, end, include_completed=False):
        """Pending tasks due in [start, end], ordered by due date then seq.

        Completed tasks are included only with ``include_completed``;
        cancelled tasks are never included.
        """
        start = parse_date(start, "start")
        end = parse_date(end, "end")
        if start > end:
            raise ValueError("start must not be after end")
        result = []
        for task in self.list_tasks():
            if task.due_date is None or not start <= task.due_date <= end:
                continue
            if task.status == "pending":
                result.append(task)
            elif task.status == "completed" and include_completed:
                result.append(task)
        result.sort(key=lambda t: (t.due_date, t.seq))
        return result

    def overdue(self, on_date):
        on_date = parse_date(on_date, "on_date")
        result = [t for t in self.list_tasks() if t.is_overdue(on_date)]
        result.sort(key=lambda t: (t.due_date, t.seq))
        return result

    def search(self, query):
        """Case-insensitive substring match on title, or exact tag match."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        needle = query.strip().lower()
        return [
            task
            for task in self.list_tasks()
            if needle in task.title.lower() or needle in task.tags
        ]

    def tasks_with_tag(self, tag):
        return self.list_tasks(tag=tag)

    def sort_by_priority(self, tasks=None):
        """Priority descending, then due date (None last), then seq."""
        if tasks is None:
            tasks = self.list_tasks()
        return sorted(
            tasks,
            key=lambda t: (
                -t.priority,
                t.due_date is None,
                t.due_date,
                t.seq,
            ),
        )

    def stats(self):
        counts = {"pending": 0, "completed": 0, "cancelled": 0}
        by_priority = {priority: 0 for priority in range(1, 6)}
        for task in self._tasks.values():
            counts[task.status] += 1
            by_priority[task.priority] += 1
        total = len(self._tasks)
        finished = counts["completed"] + counts["cancelled"]
        return {
            "total": total,
            "pending": counts["pending"],
            "completed": counts["completed"],
            "cancelled": counts["cancelled"],
            "by_priority": by_priority,
            "completion_rate": (counts["completed"] / total) if total else 0.0,
            "finished_rate": (finished / total) if total else 0.0,
        }

    def clone(self):
        """Deep-enough copy: new Task objects, same order and seq values."""
        other = Scheduler()
        for task in self.list_tasks():
            copied = Task(
                id=task.id,
                title=task.title,
                priority=task.priority,
                due_date=task.due_date,
                tags=task.tags,
                status=task.status,
                created_on=task.created_on,
                series_id=task.series_id,
                occurrence_date=task.occurrence_date,
            )
            other.add_task(copied)
            copied.seq = task.seq
        other._next_seq = self._next_seq
        other._dependencies = {
            task_id: set(deps) for task_id, deps in self._dependencies.items()
        }
        return other

    # ------------------------------------------------------------------
    # serialization (v1; see SPEC.md section 5 for the v2 upgrade)
    # ------------------------------------------------------------------
    def to_dict(self):
        """Serialize as a v1 document.  SPEC.md requires upgrading this
        to emit v2 while ``from_dict`` keeps accepting v1."""
        return {
            "version": 1,
            "tasks": [task.to_v1_dict() for task in self.list_tasks()],
        }

    @classmethod
    def from_dict(cls, data):
        """Build a scheduler from a v1 document.

        Duplicate ids, a wrong version, or a missing task list raise
        ValueError.  SPEC.md requires also accepting v2 documents.
        """
        if not isinstance(data, dict):
            raise ValueError("document must be an object")
        if data.get("version") != 1:
            raise ValueError(f"unsupported version: {data.get('version')!r}")
        raw_tasks = data.get("tasks")
        if not isinstance(raw_tasks, list):
            raise ValueError("document requires a tasks list")
        scheduler = cls()
        for entry in raw_tasks:
            scheduler.add_task(Task.from_v1_dict(entry))
        return scheduler

    # ------------------------------------------------------------------
    # feature stubs (SPEC.md sections 3-4)
    # ------------------------------------------------------------------
    def add_dependency(self, task_id, depends_on_id):
        raise NotImplementedError("add_dependency: see SPEC.md section 4")

    def remove_dependency(self, task_id, depends_on_id):
        raise NotImplementedError("remove_dependency: see SPEC.md section 4")

    def dependencies(self, task_id):
        raise NotImplementedError("dependencies: see SPEC.md section 4")

    def dependents(self, task_id):
        raise NotImplementedError("dependents: see SPEC.md section 4")

    def blocked_by(self, task_id):
        raise NotImplementedError("blocked_by: see SPEC.md section 4")

    def effective_priority(self, task_id, on_date, aging_days=7):
        raise NotImplementedError("effective_priority: see SPEC.md section 4")

    def ready_tasks(self, on_date, aging_days=7):
        raise NotImplementedError("ready_tasks: see SPEC.md section 4")

    def topological_order(self):
        raise NotImplementedError("topological_order: see SPEC.md section 4")

    def add_recurring(
        self,
        series_id,
        title,
        start,
        rule,
        window_start,
        window_end,
        priority=3,
        tags=(),
        exceptions=(),
        created_on=None,
    ):
        raise NotImplementedError("add_recurring: see SPEC.md section 4")
