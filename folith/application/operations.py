"""Minimal application-layer slice of the typed operation layer (#484/#941).

Only the propose write is wired here.  It labels the write with #484's
``write_candidate`` permission and records the author, transport source and
created candidates in the task operation log; read-only operations, explicit
confirmation flows and the remaining permission tiers stay for #484.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from folith import operation_log as _journal

PERMISSION_READ_ONLY = _journal.PERMISSION_READ_ONLY
PERMISSION_WRITE_CANDIDATE = _journal.PERMISSION_WRITE_CANDIDATE
PERMISSION_NEEDS_CONFIRMATION = _journal.PERMISSION_NEEDS_CONFIRMATION
SOURCE_GUI = _journal.SOURCE_GUI
SOURCE_CLI = _journal.SOURCE_CLI
SOURCE_MCP = _journal.SOURCE_MCP
PROPOSE_OPERATION = _journal.PROPOSE_OPERATION
OPERATION_LOG_KEY = _journal.OPERATION_LOG_KEY
now_iso = _journal.now_iso
append_operation = _journal.append_operation
operation_entries = _journal.operation_entries


def propose_operation_metadata(*, rejected_count: int = 0,
                               duplicate_count: int = 0,
                               segment_ids: Optional[Mapping[str, str]] = None,
                               source: str = SOURCE_CLI) -> Dict[str, Any]:
    """Typed metadata for one CLI propose write."""
    return {
        "operation": PROPOSE_OPERATION,
        "permission": PERMISSION_WRITE_CANDIDATE,
        "source": str(source or SOURCE_CLI),
        "origin": "changeset_import",
        "rejected_count": int(rejected_count or 0),
        "duplicate_count": int(duplicate_count or 0),
        "segment_ids": dict(segment_ids or {}),
    }


def operation_log_entries(state: Any, *, source: str = "",
                          operation: str = "") -> List[Dict[str, Any]]:
    """Read-only view of a task's operation log (future ``folith log`` base)."""
    return _journal.operation_entries(state, source=source, operation=operation)
