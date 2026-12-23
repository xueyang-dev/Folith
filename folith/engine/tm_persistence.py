"""Safe classification and persistence for the project translation memory.

``tm.json`` is a derived cache, but it still holds reviewed/pending memory that
users expect to survive a save.  ``core.load_tm`` deliberately tolerates every
read failure for read-only callers; the writer must not confuse that
tolerant-empty view with an empty file.  This module owns the writer's strict
read/classify step (missing / unreadable / corrupt), backups corrupt files, and
keeps staging cleanup from masking the real save result.
"""
from __future__ import annotations

import errno
import uuid
from collections.abc import Mapping

from folith import translation_memory as _tm_scope
from folith.engine._link import core as _c
from folith.engine import tm_store as _tm_store

#: Suffix for a corrupt TM moved aside before the writer replaces it.
CORRUPT_BACKUP_SUFFIX = ".corrupt"


class TmContentCorrupt(ValueError):
    """The TM file exists but its content is not a JSON object."""


def _is_missing(exc):
    return isinstance(exc, FileNotFoundError) or getattr(exc, "errno", None) == errno.ENOENT


def load_failed_tm(exc):
    """Empty TM returned by ``load_tm`` after a failure.

    Missing files are a normal empty memory. Every other read/decode failure is
    marked so caches never store that transient emptiness as authoritative.
    """
    tm = _tm_store._TranslationMemory()
    if not _is_missing(exc):
        tm.read_failed = True
    return tm


def tm_load_failed(tm):
    """Whether ``tm`` came from a failed read rather than a real empty file."""
    return bool(getattr(tm, "read_failed", False))


def clean_tm_entries(raw):
    """Apply the exact ``load_tm`` entry filter to a parsed mapping."""
    return {key: value for key, value in raw.items()
            if isinstance(value, dict)
            and (value.get("reviewed") or value.get("withdrawn_reason")
                 or _tm_scope.tm_provenance_tier(value)
                 == _tm_scope.TM_PROVENANCE_GENERATED)
            and _c._tm_eligible(_c.tm_unscope_key(key)[1], value.get("target"))}


def _read_existing(path):
    """Return cleaned existing entries, or ``None`` when the file is missing.

    I/O failures propagate untouched so the caller leaves the original file
    exactly as it was. Decode/shape failures raise :class:`TmContentCorrupt` so
    the caller can move the damaged file aside and continue.
    """
    try:
        payload = _c._atomic_file.read_shared_bytes(path)
    except FileNotFoundError:
        return None
    try:
        raw = _c._storage_json.loads(payload, utf8_only=True)
    except (ValueError, UnicodeError, TypeError) as exc:
        raise TmContentCorrupt(str(exc)) from exc
    if not isinstance(raw, dict):
        raise TmContentCorrupt("翻译记忆文件不是 JSON 对象")
    return clean_tm_entries(raw)


def _backup_corrupt(path):
    """Rename the corrupt file to an unused ``.corrupt[.N]`` sibling."""
    candidate = path.with_name(path.name + CORRUPT_BACKUP_SUFFIX)
    counter = 0
    while candidate.exists():
        counter += 1
        candidate = path.with_name(
            f"{path.name}{CORRUPT_BACKUP_SUFFIX}.{counter}")
    path.rename(candidate)
    return candidate


def _discard_staging(path):
    """Best-effort cleanup: never masks a write error or fails a saved file."""
    try:
        _c._atomic_file.unlink_file(path)
    except Exception:  # noqa: BLE001 - cleanup must not change the save result
        pass


def save_tm(tm, project_id=None):
    """Persist TM with strict read classification and safe corrupt backup."""
    p = _c.tm_path(project_id)
    with _c._persistence_profiler.phase("tm_prepare"):
        _c._ensure_tm_dir(p)
    with _c._job_lock.exclusive(p.with_suffix(".write.lock")):
        existing = None
        corrupt = False
        try:
            existing = _read_existing(p)
        except TmContentCorrupt:
            _backup_corrupt(p)
            corrupt = True
        if isinstance(tm, _c._TranslationMemory):
            # The lock covers re-read, delta merge and replacement across tasks
            # and processes. Unchanged stale entries must not resurrect deletes.
            if corrupt and not tm_load_failed(tm):
                merged = dict(tm)
            else:
                merged = dict(existing or {})
                for key in tm.baseline.keys() - tm.keys():
                    merged.pop(key, None)
                for key, value in tm.items():
                    if key not in tm.baseline or value != tm.baseline[key]:
                        merged[key] = value
        else:
            # Explicit replacement mappings (project import/initialisation).
            merged = dict(tm)
        tmp = p.with_name(f"{p.name}.{uuid.uuid4().hex}.tmp")
        try:
            with _c._persistence_profiler.phase("tm_json_serialization") as sink:
                encoded = _c._storage_json.dumps(merged)
                sink.serialized(len(encoded))
            with _c._persistence_profiler.phase("tm_file_write") as sink:
                _c._write_tm_bytes(tmp, encoded)
                sink.written(len(encoded))
            with _c._persistence_profiler.phase("tm_atomic_replace"):
                _c._atomic_file.replace_file(tmp, p)
        finally:
            _discard_staging(tmp)
        if isinstance(tm, _c._TranslationMemory):
            tm.baseline = {key: dict(value) for key, value in tm.items()}

def _write_merged_mapping(path, merged):
    """Atomically persist an already-merged TM mapping (caller holds lock)."""
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with _c._persistence_profiler.phase("tm_json_serialization") as sink:
            encoded = _c._storage_json.dumps(merged)
            sink.serialized(len(encoded))
        with _c._persistence_profiler.phase("tm_file_write") as sink:
            _c._write_tm_bytes(tmp, encoded)
            sink.written(len(encoded))
        with _c._persistence_profiler.phase("tm_atomic_replace"):
            _c._atomic_file.replace_file(tmp, path)
    finally:
        _discard_staging(tmp)


def save_tm_add_only(entries, project_id=None):
    """Append-only TM write: re-read on disk under ``.write.lock``.

    Existing entries are never overwritten.  ``entries`` may be a mapping or
    an iterable of ``(key, record)`` pairs.  A candidate whose key already
    exists on disk is reported as ``skipped`` when the stored target matches
    the incoming target, or ``conflict`` when it differs; only keys absent
    from the locked disk snapshot are written (within one atomic replace).
    Unlike ``save_tm``, this never merges a caller-supplied baseline over the
    disk, so a concurrent writer that committed a reviewed/user-confirmed
    translation keeps it.

    Returns ``{"written", "added", "changed", "skipped", "conflicts",
    "entries"}`` where ``entries`` carries each key's outcome and local /
    incoming target for reporting.
    """
    if isinstance(entries, Mapping):
        items = list(entries.items())
    else:
        items = list(entries or [])
    p = _c.tm_path(project_id)
    with _c._persistence_profiler.phase("tm_prepare"):
        _c._ensure_tm_dir(p)
    with _c._job_lock.exclusive(p.with_suffix(".write.lock")):
        existing = None
        try:
            existing = _read_existing(p)
        except TmContentCorrupt:
            _backup_corrupt(p)
            existing = None
        merged = dict(existing or {})
        report = []
        written = skipped = conflicts = 0
        for key, record in items:
            key_text = str(key or "")
            if not key_text or not isinstance(record, Mapping):
                continue
            incoming = str(record.get("target") or "").strip()
            source = _c.tm_unscope_key(key_text)[1]
            if key_text in merged:
                current = merged.get(key_text)
                local = str(current.get("target") or "").strip() \
                    if isinstance(current, Mapping) else ""
                if local == incoming:
                    skipped += 1
                    action = "skipped"
                else:
                    conflicts += 1
                    action = "conflict"
                report.append({
                    "key": key_text, "source": source, "action": action,
                    "local": local, "incoming": incoming,
                })
                continue
            merged[key_text] = dict(record)
            written += 1
            report.append({
                "key": key_text, "source": source, "action": "written",
                "local": "", "incoming": incoming,
            })
        if written:
            _write_merged_mapping(p, merged)
    return {
        "written": written,
        "added": written,
        "changed": bool(written),
        "skipped": skipped,
        "conflicts": conflicts,
        "entries": report,
    }


# Unexported-friendly alias for callers that prefer the explicit verb form.
add_tm_entries = save_tm_add_only
