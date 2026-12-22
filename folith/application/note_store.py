"""Per-segment notes on disk, kept out of the task state (#820).

Notes are translator/reviewer comments.  They live next to the task rather than
inside ``state.json`` so freezing a delivery cannot be invalidated by a comment,
and so the workbench can save one without touching the document state.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from folith.storage import persistence_guard as _persistence_guard

SEGMENT_NOTES_FILE = "segment_notes.json"


def notes_path(job_id: str) -> Path:
    import core

    return core.job_dir(job_id) / SEGMENT_NOTES_FILE


def _clean_notes(data) -> dict[str, dict]:
    if not isinstance(data, dict):
        return {}
    return {str(key): dict(value) for key, value in (data or {}).items()
            if isinstance(value, dict) and str(value.get("text") or "").strip()}


def read_notes(job_id: str) -> dict[str, dict]:
    """``{segment_uid: {"text", "updated_at"}}``; unreadable means no notes."""
    try:
        data = json.loads(notes_path(job_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return _clean_notes(data)


def write_note(job_id: str, segment_uid: str, text: str) -> dict | None:
    """Save (or delete, for empty text) one note and return its record.

    The whole table is still read/serialized here because the file is one JSON
    document, but callers run this on a worker thread.  The UI receives only the
    returned record and updates one row.
    """
    path = notes_path(job_id)
    existing = _persistence_guard.recover_existing_json_for_write(
        path, validate=lambda value: isinstance(value, dict))
    notes = _clean_notes({} if existing is _persistence_guard.MISSING else existing)
    value = str(text or "").strip()
    record = None
    if value:
        record = {
            "text": value,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        notes[str(segment_uid)] = record
    else:
        notes.pop(str(segment_uid), None)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(notes, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return dict(record) if record is not None else None
