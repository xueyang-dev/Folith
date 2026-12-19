"""Version 2 job snapshots keep immutable source layout beside state.json."""
from __future__ import annotations

import hashlib
import os
import re
import threading
import uuid
from pathlib import Path

from . import json_codec
from .atomic_file import read_shared_bytes, replace_file, stat_shared

VERSION_KEY = "state_storage_version"
REFERENCE_KEY = "state_cold"
VIEW_KEY = "_omitted_source_layout"
VERSION = 2
PREVIOUS_STATE = "state.pre-0.8.6.json"
PREVIOUS_JOURNAL = "state_journal.pre-0.8.6.jsonl"
_ROOT_FIELDS = ("segment_source_spans", "segment_source_marks")
_MARKER = {"$state_cold": True}
_FILENAME = re.compile(r"state-cold-([0-9a-f]{64})\.json")
_cache_lock = threading.Lock()
_cached = None


class ColdStateError(RuntimeError):
    """An unsupported or damaged task snapshot. Its files must be retained."""


def is_sidecar(name: str) -> bool:
    return _FILENAME.fullmatch(name) is not None


def is_view_or_cold(state: dict) -> bool:
    """True for a workbench view or raw cold snapshot: never save or reuse it as a full state."""
    return any(key in state for key in (VIEW_KEY, VERSION_KEY, REFERENCE_KEY))


def reference(state: dict) -> dict | None:
    """Validate the disk header without opening the sidecar."""
    if VERSION_KEY not in state and REFERENCE_KEY not in state:
        return None
    version = state.get(VERSION_KEY)
    if type(version) is not int or version != VERSION:
        raise ColdStateError(f"任务快照格式 {version!r} 需要兼容的 Folith 版本。")
    ref = state.get(REFERENCE_KEY)
    report = state.get("extraction_report")
    if (ref is None and REFERENCE_KEY in state
            and not (isinstance(report, dict) and report.get("document_ir") == _MARKER)
            and all(state.get(key) != _MARKER for key in _ROOT_FIELDS)):
        return None  # this task previously migrated and has since cleared its layout
    if (not isinstance(ref, dict) or not isinstance(ref.get("sha256"), str)
            or re.fullmatch(r"[0-9a-f]{64}", ref["sha256"]) is None
            or type(ref.get("size")) is not int or ref["size"] <= 0):
        raise ColdStateError("任务快照的边车引用损坏。请从备份恢复任务目录。")
    return ref


def describe(payload: bytes) -> dict:
    return {"sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload)}


def filename(ref: dict) -> str:
    return f"state-cold-{ref['sha256']}.json"


def _damaged(path: Path) -> ColdStateError:
    return ColdStateError(f"任务布局边车缺失或校验失败：{path.name}。"
                          f"请从完整备份恢复。若目录含 {PREVIOUS_STATE}，可在副本中恢复升级前状态。")


def check_size(directory: Path, ref: dict):
    path = directory / filename(ref)
    try:
        stat = stat_shared(path)
    except OSError as exc:
        raise _damaged(path) from exc
    if stat.st_size != ref["size"]:
        raise _damaged(path)
    return (path, stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)


def read_bytes(directory: Path, ref: dict) -> bytes:
    path = directory / filename(ref)
    try:
        payload = read_shared_bytes(path)
    except OSError as exc:
        raise _damaged(path) from exc
    if describe(payload) != ref:
        raise _damaged(path)
    return payload


def load(directory: Path, ref: dict) -> dict:
    """Borrow the last verified layout. Only a caller's full copy is mutable."""
    global _cached
    signature = check_size(directory, ref)
    with _cache_lock:
        if _cached is not None and _cached[0] == signature:
            return _cached[1]
        try:
            payload = json_codec.loads(read_bytes(directory, ref), utf8_only=True)
        except (UnicodeError, ValueError) as exc:
            raise _damaged(signature[0]) from exc
        if not isinstance(payload, dict) or not payload or any(
                key not in ("document_ir", *_ROOT_FIELDS) for key in payload):
            raise _damaged(signature[0])
        _cached = (signature, payload)
        return payload


def invalidate(job_id: str | None = None) -> None:
    global _cached
    with _cache_lock:
        if _cached is not None and (job_id is None or _cached[0][0].parent.name == str(job_id)):
            _cached = None


def split(state: dict) -> tuple[dict, dict]:
    """Copy only containers that change. Empty legacy values stay inline."""
    hot = dict(state)
    cold = {}
    if state.get("streaming_ingest") and not state.get("p1_done"):
        return hot, cold  # extraction is still changing at page cadence
    report = state.get("extraction_report")
    if isinstance(report, dict) and report.get("document_ir"):
        cold["document_ir"] = report["document_ir"]
        hot["extraction_report"] = dict(report, document_ir=_MARKER)
    for key in _ROOT_FIELDS:
        if state.get(key):
            cold[key] = state[key]
            hot[key] = _MARKER
    return hot, cold


def project(directory: Path, state: dict, *, include_layout: bool) -> dict:
    """Produce a normal map, overlaying only fields still referenced after replay."""
    ref = reference(state)
    out = dict(state)
    out.pop(VERSION_KEY, None)
    out.pop(REFERENCE_KEY, None)
    if ref is None:
        return out
    markers = []
    report = out.get("extraction_report")
    if isinstance(report, dict) and report.get("document_ir") == _MARKER:
        out["extraction_report"] = {key: value for key, value in report.items() if key != "document_ir"}
        markers.append("document_ir")
    for key in _ROOT_FIELDS:
        if out.get(key) == _MARKER:
            del out[key]
            markers.append(key)
    if not markers:
        return out
    out[VIEW_KEY] = (ref, tuple(markers))
    if include_layout:
        return materialize(directory, out)
    check_size(directory, ref)
    return out


def materialize(directory: Path, view: dict) -> dict:
    omitted = view.get(VIEW_KEY)
    if omitted is None:
        return view
    ref, fields = omitted
    layout = load(directory, ref)
    out = dict(view)
    del out[VIEW_KEY]
    if any(key not in layout for key in fields):
        raise _damaged(directory / filename(ref))
    for key in fields:
        if key == "document_ir":
            out["extraction_report"] = dict(out.get("extraction_report") or {}, document_ir=layout[key])
        else:
            out[key] = layout[key]
    return out


def write_durable(path: Path, payload: bytes) -> None:
    with path.open("wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def sync_directory(path: Path) -> None:
    if hasattr(os, "O_DIRECTORY"):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def sync_after_commit(directory: Path) -> bool:
    """A failed directory flush must not report a successful replace as undone."""
    try:
        sync_directory(directory)
    except OSError:
        return False
    return True


def publish(path: Path, payload: bytes, *, snapshot: bool = False) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        write_durable(tmp, payload)
        replace_file(tmp, path)
        if snapshot:
            sync_after_commit(path.parent)
        else:
            sync_directory(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def retain_legacy(path: Path, payload: bytes, journal: Path) -> None:
    previous = path.with_name(PREVIOUS_STATE)
    try:
        pending = read_shared_bytes(journal)
    except FileNotFoundError:
        pending = None
    journal_copy = path.with_name(PREVIOUS_JOURNAL)
    if pending:
        publish(journal_copy, pending)
    elif journal_copy.exists():
        journal_copy.unlink()
    # Publishing the snapshot last marks the pair as complete on retry.
    publish(previous, payload)


def store(directory: Path, layout: dict, previous: dict | None, encode) -> dict:
    if previous is not None and load(directory, previous) == layout:
        return previous
    payload = encode(layout)
    ref = describe(payload)
    path = directory / filename(ref)
    if path.exists():
        read_bytes(directory, ref)  # verify an existing generation before using it
    else:
        publish(path, payload)
    return ref


def recycle(directory: Path, current: dict | None, previous: dict | None) -> None:
    """Keep the current and immediately preceding generations after commit."""
    keep = {filename(ref) for ref in (current, previous) if ref is not None}
    try:
        for path in directory.glob("state-cold-*.json"):
            if is_sidecar(path.name) and path.name not in keep:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass  # a concurrent Windows reader may keep a generation alive
    except OSError:
        pass  # housekeeping is never part of the snapshot commit
