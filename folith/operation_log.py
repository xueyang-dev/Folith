"""Durable operation journal for candidate writes (#484/#941/#270).

The typed operation catalog and permission enforcement live in
``folith.application.operations``.  This module owns the durable journal format:
entries carry the #484 permission label, the transport source (``gui`` / ``cli``
/ ``mcp``, per #487), the caller's author, the change source metadata and the
created candidate ids.  Dry-run, read-only and duplicate-submit paths never
append an entry.

Storage (#270)
--------------
* The full history is an append-only sidecar, ``<job_dir>/operation_log.jsonl``
  (one compact JSON object per line).
* ``state["operation_log"]`` keeps only the most recent
  ``OPERATION_LOG_RECENT_LIMIT`` entries so older readers still see a list, and
  ``state["operation_log_summary"]`` records the job id, total count and last
  sequence.  Legacy tasks with an unbounded list are read as-is and migrated to
  the sidecar on the next write.
* The sidecar is flushed only *after* ``state.json`` has been atomically
  replaced.  A failed state save therefore never leaves a dangling sidecar
  record and a retry reuses the same sequence.  A crash between the two writes
  leaves the entry in the bounded state window; the next save backfills it.
* Readers skip malformed/torn lines (a crash during an append is readable and
  never raises), and a torn trailing line is kept separate from the next append.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from folith.storage import json_codec

OPERATION_LOG_KEY = "operation_log"
OPERATION_LOG_SUMMARY_KEY = "operation_log_summary"
OPERATION_LOG_FILE = "operation_log.jsonl"
OPERATION_LOG_VERSION = 1

#: How many recent entries stay inside ``state.json``.  The sidecar is the
#: complete history; the state window only keeps small tasks self-contained and
#: old readers working.
OPERATION_LOG_RECENT_LIMIT = 20
#: Backwards-friendly alias for callers/tests that used the shorter wording.
RECENT_ENTRIES_LIMIT = OPERATION_LOG_RECENT_LIMIT

_TAIL_LINES = max(OPERATION_LOG_RECENT_LIMIT + 16, 64)
_TAIL_BYTES = 256 * 1024
_WRITE_LOCK = threading.Lock()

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


def _output_dir(output_dir: Any = None) -> Path:
    if output_dir is not None:
        return Path(output_dir)
    import core  # noqa: PLC0415 - same lazy boundary as the rest of application

    return Path(core.OUTPUT_DIR)


def operation_log_path(job_id: Any, output_dir: Any = None) -> Path:
    """Path of the append-only operation sidecar for *job_id*."""
    from folith.storage import job_repository  # noqa: PLC0415

    return job_repository.job_dir(_output_dir(output_dir), job_id) / OPERATION_LOG_FILE


def _state_entries(state: Any) -> List[Dict[str, Any]]:
    if not isinstance(state, Mapping):
        return []
    raw = state.get(OPERATION_LOG_KEY)
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, Mapping)]


def _entry_sequence(entry: Mapping[str, Any]) -> int:
    value = entry.get("sequence")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return 0


def _entry_key(entry: Mapping[str, Any]) -> tuple:
    operation_id = str(entry.get("operation_id") or "")
    if operation_id:
        return ("id", operation_id)
    sequence = _entry_sequence(entry)
    if sequence:
        return ("seq", sequence, str(entry.get("operation") or ""),
                str(entry.get("timestamp") or ""))
    try:
        encoded = json_codec.dumps(dict(entry)).decode("utf-8", "replace")
    except (TypeError, ValueError):
        encoded = repr(dict(entry))
    return ("json", encoded)


def _parse_sidecar_line(line: bytes) -> Optional[Dict[str, Any]]:
    if not line.strip():
        return None
    try:
        item = json_codec.loads(line)
    except (ValueError, UnicodeError, TypeError):
        return None
    if not isinstance(item, Mapping):
        return None
    return dict(item)


def _read_sidecar_entries(path: Path) -> List[Dict[str, Any]]:
    """Read every readable line; malformed/torn lines are skipped, never raised."""
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    rows: List[Dict[str, Any]] = []
    for line in raw.split(b"\n"):
        item = _parse_sidecar_line(line)
        if item is not None:
            rows.append(item)
    return rows


def _read_sidecar_tail(path: Path, *, max_lines: int = _TAIL_LINES,
                       max_bytes: int = _TAIL_BYTES) -> List[Dict[str, Any]]:
    """Parse only the tail of the sidecar for the common fast path."""
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            if size <= 0:
                return []
            start = max(0, size - max_bytes)
            stream.seek(start)
            raw = stream.read()
    except OSError:
        return []
    lines = raw.split(b"\n")
    if start > 0:
        lines = lines[1:]  # the first slice starts inside a record
    if lines and lines[-1] == b"":
        lines = lines[:-1]
    rows: List[Dict[str, Any]] = []
    for line in lines:
        item = _parse_sidecar_line(line)
        if item is not None:
            rows.append(item)
    if start > 0 and not rows:
        # The last record itself is larger than the tail budget; read it whole.
        rows = _read_sidecar_entries(path)
    if len(rows) > max_lines:
        rows = rows[-max_lines:]
    return rows


def _merge_entries(*groups: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    seen = set()
    for group in groups:
        for item in group:
            if not isinstance(item, Mapping):
                continue
            row = dict(item)
            key = _entry_key(row)
            if key in seen:
                continue
            seen.add(key)
            merged.append(row)
    if merged and all(_entry_sequence(row) for row in merged):
        merged.sort(key=_entry_sequence)
    return merged


def _filter_entries(rows: List[Dict[str, Any]], *, source: str = "",
                    operation: str = "") -> List[Dict[str, Any]]:
    if source:
        rows = [row for row in rows if str(row.get("source") or "") == source]
    if operation:
        rows = [row for row in rows
                if str(row.get("operation") or "") == operation]
    return rows


def read_operation_log(job_id: Any, state: Any = None, *, output_dir: Any = None,
                       source: str = "", operation: str = "") -> List[Dict[str, Any]]:
    """Read the complete operation history for *job_id* (sidecar + state legacy).

    Old tasks whose entries only live in ``state["operation_log"]`` stay
    readable; entries present in both places are de-duplicated by
    ``operation_id``.  A missing or damaged sidecar never raises.
    """
    sidecar = _read_sidecar_entries(operation_log_path(job_id, output_dir)) if job_id else []
    rows = _merge_entries(sidecar, _state_entries(state))
    return _filter_entries(rows, source=source, operation=operation)


def operation_entries(state: Any, *, source: str = "",
                      operation: str = "", job_id: Any = "",
                      output_dir: Any = None) -> List[Dict[str, Any]]:
    """Read-only projection of recorded operations, optionally filtered.

    When the state carries an ``operation_log_summary`` (or *job_id* is given)
    the sidecar is merged in so callers see the full history, not just the
    bounded recent window kept in state.
    """
    rows = _state_entries(state)
    target = str(job_id or "")
    if not target and isinstance(state, Mapping):
        summary = state.get(OPERATION_LOG_SUMMARY_KEY)
        if isinstance(summary, Mapping):
            target = str(summary.get("job_id") or "")
    if target:
        sidecar = _read_sidecar_entries(operation_log_path(target, output_dir))
        rows = _merge_entries(sidecar, rows)
    return _filter_entries(rows, source=source, operation=operation)


def _append_sidecar_rows(path: Path, rows: List[Dict[str, Any]]) -> int:
    if not rows:
        return 0
    payload = b"".join(json_codec.dumps(row) + b"\n" for row in rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCK:
        prefix = b""
        try:
            size = path.stat().st_size
            if size:
                with path.open("rb") as stream:
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b"\n":
                        prefix = b"\n"  # keep a torn tail on its own line
        except OSError:
            pass
        stream = path.open("ab")
        try:
            stream.write(prefix + payload)
            stream.flush()
            os.fsync(stream.fileno())
        finally:
            stream.close()
    return len(rows)


def _append_missing_entries(job_id: Any, entries: Iterable[Mapping[str, Any]],
                            output_dir: Any = None) -> int:
    rows = [dict(entry) for entry in entries if isinstance(entry, Mapping)]
    if not job_id or not rows:
        return 0
    path = operation_log_path(job_id, output_dir)
    tail = _read_sidecar_tail(path)
    seen = {_entry_key(row) for row in tail}
    max_sequence = max((_entry_sequence(row) for row in tail), default=0)
    missing: List[Dict[str, Any]] = []
    for row in sorted(rows, key=_entry_sequence):
        key = _entry_key(row)
        if key in seen:
            continue
        sequence = _entry_sequence(row)
        if sequence and max_sequence and sequence <= max_sequence:
            # Older than the scanned tail: it was appended before this window.
            seen.add(key)
            continue
        missing.append(row)
        seen.add(key)
        if sequence > max_sequence:
            max_sequence = sequence
    return _append_sidecar_rows(path, missing)


def flush_after_save(job_id: Any, state: Any, output_dir: Any = None) -> int:
    """Backfill the sidecar from the committed state window.

    Called after ``state.json`` was atomically replaced.  Best effort by
    design: a sidecar I/O error must not turn an already-committed state save
    into an apparent failure; the recent state window keeps the entry visible
    and the next save retries.
    """
    try:
        rows = _state_entries(state)
        if not rows:
            return 0
        return _append_missing_entries(job_id, rows, output_dir)
    except OSError:
        return 0


def _safe_int(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _next_sequence(job_id: Any, entries: List[Any], state: Mapping[str, Any],
                   output_dir: Any = None) -> int:
    highest = max((_entry_sequence(row) for row in entries
                   if isinstance(row, Mapping)), default=0)
    summary = state.get(OPERATION_LOG_SUMMARY_KEY)
    if isinstance(summary, Mapping):
        highest = max(highest, _safe_int(summary.get("last_sequence")),
                      _safe_int(summary.get("count")))
    if job_id:
        tail = _read_sidecar_tail(operation_log_path(job_id, output_dir))
        highest = max(highest, max((_entry_sequence(row) for row in tail), default=0))
    return max(highest, len(entries)) + 1


def _job_state_exists(job_id: Any, output_dir: Any = None) -> bool:
    try:
        return (operation_log_path(job_id, output_dir).parent / "state.json").exists()
    except OSError:
        return False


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
    output_dir: Any = None,
) -> Dict[str, Any]:
    """Append one operation entry to ``state`` (caller saves atomically).

    The new entry lands in the bounded state window; ``core.save_job_state``
    flushes it to the append-only sidecar after the state snapshot commits.
    """
    entries = state.get(OPERATION_LOG_KEY)
    if not isinstance(entries, list):
        entries = []
        state[OPERATION_LOG_KEY] = entries
    sequence = _next_sequence(job_id, entries, state, output_dir)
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
    if len(entries) > OPERATION_LOG_RECENT_LIMIT:
        dropped = entries[:-OPERATION_LOG_RECENT_LIMIT]
        del entries[:-OPERATION_LOG_RECENT_LIMIT]
        # Legacy tasks may hold more entries than the window.  Those older
        # entries are already committed in state.json, so moving them to the
        # sidecar before trimming cannot leave a dangling record; the new entry
        # itself is still only in the state window until the save commits.
        if job_id and _job_state_exists(job_id, output_dir):
            try:
                _append_missing_entries(job_id, dropped, output_dir)
            except OSError:
                pass
    summary = state.get(OPERATION_LOG_SUMMARY_KEY)
    summary = dict(summary) if isinstance(summary, Mapping) else {}
    summary["job_id"] = str(job_id or summary.get("job_id") or "")
    summary["count"] = max(_safe_int(summary.get("count")), sequence)
    summary["last_sequence"] = sequence
    summary["file"] = OPERATION_LOG_FILE
    state[OPERATION_LOG_SUMMARY_KEY] = summary
    return entry
