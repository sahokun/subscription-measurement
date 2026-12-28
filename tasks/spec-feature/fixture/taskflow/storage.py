"""JSON persistence and the v1 -> v2 document migration.

The file helpers already work: they delegate to
``Scheduler.to_dict`` / ``Scheduler.from_dict``, so they pick up the v2
format automatically once those methods are upgraded per SPEC.md
section 5.  ``migrate_v1_to_v2`` itself is a stub.
"""

from __future__ import annotations

import copy
import json

from .scheduler import Scheduler


def dumps(scheduler):
    """Serialize a scheduler to a JSON string (sorted keys, UTF-8 text)."""
    return json.dumps(scheduler.to_dict(), ensure_ascii=False, sort_keys=True)


def loads(text):
    """Parse a JSON string produced by :func:`dumps` (v1 or v2)."""
    if not isinstance(text, str):
        raise ValueError("loads expects a string")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from None
    return Scheduler.from_dict(data)


def save_scheduler(scheduler, path):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(dumps(scheduler))
        handle.write("\n")


def load_scheduler(path):
    with open(path, encoding="utf-8") as handle:
        return loads(handle.read())


def validate_document_shape(data):
    """Cheap structural check shared by the loaders.

    Returns the document version.  Raises ValueError unless ``data`` is
    an object with an integer version and a list of task objects each
    carrying string id/title fields.  Deeper validation (duplicate ids,
    dependency references, cycles) happens in Scheduler.from_dict.
    """
    if not isinstance(data, dict):
        raise ValueError("document must be an object")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError(f"version must be an int: {version!r}")
    tasks = data.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("document requires a tasks list")
    for entry in tasks:
        if not isinstance(entry, dict):
            raise ValueError(f"task entry must be an object: {entry!r}")
        if not isinstance(entry.get("id"), str):
            raise ValueError("task entry requires a string id")
        if not isinstance(entry.get("title"), str):
            raise ValueError("task entry requires a string title")
    return version


def deep_copy_document(data):
    """Return an independent copy of a parsed document."""
    return copy.deepcopy(data)


def migrate_v1_to_v2(data):
    """Return ``data`` (a v1 document) rewritten as a v2 document.

    Pure function: the input must not be mutated.  See SPEC.md section 5
    for field defaults and for which inputs are rejected.
    """
    raise NotImplementedError("migrate_v1_to_v2: see SPEC.md section 5")
