"""Minimal durable operation log for CLI candidate writes (#484/#941).

The full typed operation layer (permission registry, general operation journal
and every human-gated write) belongs to #484.  This module is the small slice
#941 needs now: a candidate-changing propose records one entry in the task state
(``state["operation_log"]``) inside the same snapshot transaction that stores
the protected candidates.  Entries carry the #484 permission label, the
transport source (``gui`` / ``cli`` / ``mcp``, per #487), the caller's author,
the change source metadata and the created candidate ids.  Dry-run, read-only
and duplicate-submit paths never append an entry.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

OPERATION_LOG_KEY = "operation_log"
OPERATION_LOG_VERSION = 1

#: #484 permission tiers.  Only the ``write_candidate`` tier is used by the
#: propose slice; the remaining tiers are vocabulary, not an enforcement layer.
PERMISSION_READ_ONLY = "read_only"
PERMISSION_WRITE_CANDIDATE = "write_candidate"
PERMISSION_NEEDS_CONFIRMATION = "needs_confirmation"

SOURCE_GUI = "gui"
SOURCE_CLI = "cli"
SOURCE_MCP = "mcp"

PROPOSE_OPERATION = "propose"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def operation_entries(state: Any, *, source: str = "",
                      operation: str = "") -> List[Dict[str, Any]]:
    """Read-only projection of recorded operations, optionally filtered."""
    if not isinstance(state, Mapping):
        return []
    raw = state.get(OPERATION_LOG_KEY)
    if not isinstance(raw, list):
        return []
    rows = [dict(item) for item in raw if isinstance(item, Mapping)]
    if source:
        rows = [row for row in rows if str(row.get("source") or "") == source]
    if operation:
        rows = [row for row in rows
                if str(row.get("operation") or "") == operation]
    return rows


def _unique(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for value in values:
        text = str(value or "")
        if text and text not in out:
            out.append(text)
    return out


def append_operation(
    state: Dict[str, Any],
    *,
    operation: str,
    permission: str,
    source: str,
    author: str = "",
    job_id: str = "",
    created: Iterable[Mapping[str, Any]] = (),
    rejected_count: int = 0,
    duplicate_count: int = 0,
    origin: str = "",
    segment_ids: Optional[Mapping[str, str]] = None,
    timestamp: str = "",
) -> Dict[str, Any]:
    """Append one operation entry to ``state`` (caller saves atomically)."""
    entries = state.get(OPERATION_LOG_KEY)
    if not isinstance(entries, list):
        entries = []
        state[OPERATION_LOG_KEY] = entries
    sequence = len(entries) + 1
    created_views = [view for view in (created or ())
                     if isinstance(view, Mapping)]
    mapping = segment_ids if isinstance(segment_ids, Mapping) else {}
    changes: List[Dict[str, Any]] = []
    authors: List[str] = []
    change_sources: List[str] = []
    candidate_ids: List[str] = []
    for view in created_views:
        change_hash = str(view.get("change_hash") or "")
        segment_uid = str(view.get("segment_uid") or "")
        row_author = str(view.get("author") or "").strip()
        row_source = str(view.get("candidate_source")
                         or view.get("change_source") or "").strip()
        candidate_id = str(view.get("candidate_id") or "")
        candidate_ids.append(candidate_id)
        if row_author:
            authors.append(row_author)
        if row_source:
            change_sources.append(row_source)
        changes.append({
            "candidate_id": candidate_id,
            "segment_id": str(mapping.get(change_hash) or segment_uid),
            "segment_uid": segment_uid,
            "author": row_author,
            "source": row_source,
            "base_hash": str(view.get("base_hash") or ""),
            "change_hash": change_hash,
            "status": str(view.get("status") or ""),
        })
    authors = _unique(authors)
    change_sources = _unique(change_sources)
    primary_author = str(author or "").strip() or (
        authors[0] if authors else "")
    if primary_author and primary_author not in authors:
        authors.insert(0, primary_author)
    entry: Dict[str, Any] = {
        "schema_version": OPERATION_LOG_VERSION,
        "sequence": sequence,
        "operation_id": f"op-{job_id or 'job'}-{sequence:05d}",
        "operation": str(operation or PROPOSE_OPERATION),
        "permission": str(permission or PERMISSION_WRITE_CANDIDATE),
        "source": str(source or SOURCE_CLI),
        "author": primary_author,
        "authors": authors,
        "timestamp": str(timestamp or now_iso()),
        "job_id": str(job_id or ""),
        "dry_run": False,
        "candidate_ids": candidate_ids,
        "changes": changes,
        "created_count": len(created_views),
        "rejected_count": int(rejected_count or 0),
        "duplicate_count": int(duplicate_count or 0),
    }
    if origin:
        entry["origin"] = str(origin)
    if change_sources:
        entry["change_sources"] = change_sources
        entry["change_source"] = (
            change_sources[0] if len(change_sources) == 1 else "")
    entries.append(entry)
    return entry
