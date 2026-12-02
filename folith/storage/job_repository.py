"""Authoritative state storage repository and derived summary read-model.

Architectural guarantees:
1. `state.json` remains the single authoritative ground truth.
2. `load_job_state` employs a file signature cache (mtime_ns, size) to eliminate
   expensive repeated disk parsing and migration while auto-invalidating on atomic replace.
3. Cache returns deep-copied snapshots to prevent caller mutations from polluting the cache.
4. `summary.json` is a lightweight derived read model written ONLY during mutation paths.
5. The read path has strictly NO write side-effects: missing summaries fall back to
   loading state without creating or touching files on disk.
"""
from __future__ import annotations

import collections
import copy
import json
from datetime import datetime, timezone
import os
import pickle
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from folith import profiler
from folith.storage import state_journal
from folith.storage.atomic_file import read_shared_text, replace_file, stat_shared

# Cache mapping (job_id, mtime_ns, file_size, journal_mtime_ns, journal_size)
# -> normalized state dict.  The journal is part of the signature because a
# load replays it: without it, a journal append between two snapshots would be
# invisible to every reader until the next snapshot.
_STATE_CACHE: collections.OrderedDict[Tuple[str, int, int, int, int], Dict[str, Any]] = collections.OrderedDict()
# #654: a cached entry is a *parsed* book state (issue: 2.1 MB of state.json is
# several MB in Python).  The endurance run kept up to 256 of them (~1.5 GB) while
# only the current task and the one the user just left are ever re-read: the GUI
# polls the open task, and the home list is served by the summary read model.
# Two entries keep the open task's snapshot and one fall-back for a quick switch
# or a return to the import screen; W-64 measured that this alone halves the
# Windows slope (+2.96 -> +1.69 MB/round) with no 3-ms+ reload visible in a task
# switch (measure with scripts/state_cache_switch_benchmark.py).
_STATE_CACHE_MAX_ENTRIES = 2
# The normalized state and its replay position have the same lifetime. A file
# identity change or a new snapshot requires a cold load, never a suffix read.
_STATE_REPLAY = {}
_STATE_CACHE_LOCK = threading.RLock()
# Last locally written revision, tied to the actual file that was replaced.
# Repeated pipeline saves need no full JSON parse; another writer's atomic
# replacement changes the signature and forces the authoritative read.
_SNAPSHOT_REVISIONS = collections.OrderedDict()

# Directories already created in this process, keyed by (output_dir, job_id).
# `mkdir(parents=True, exist_ok=True)` is still a syscall on every save; on a
# per-batch save path that is pure overhead for a directory that exists.
_DIR_READY: set = set()
_DIR_READY_LOCK = threading.Lock()

# Serializer for the authoritative snapshot and the derived summary.
# ``indent=2`` is presentation, not data: the compact encoder emits the same
# keys, values, ordering and Unicode escaping with fewer bytes, which is what
# the write path actually pays for.  Measured in
# ``scripts/persistence_serializer_benchmark.py``.
#
# Public because the project translation memory (written by ``core.save_tm``)
# is the same kind of artifact read back with ``json.loads``; sharing one
# definition keeps the two writers from drifting apart.
COMPACT_JSON = {"ensure_ascii": False, "separators": (",", ":")}

_COMPACT_JSON = COMPACT_JSON

_STATS = {
    "cache_hits": 0,
    "cache_misses": 0,
    "disk_reads": 0,
}


def get_cache_stats() -> Dict[str, int]:
    return dict(_STATS)


def reset_cache_stats() -> None:
    _STATS["cache_hits"] = 0
    _STATS["cache_misses"] = 0
    _STATS["disk_reads"] = 0


def invalidate_cache(job_id: Optional[str] = None) -> None:
    """Clear cached state snapshots for a specific job or all jobs."""
    with _STATE_CACHE_LOCK:
        _invalidate_cache(job_id)


def _invalidate_cache(job_id: Optional[str] = None) -> None:
    if job_id is None:
        _STATE_CACHE.clear()
        _STATE_REPLAY.clear()
        _SNAPSHOT_REVISIONS.clear()
        with _DIR_READY_LOCK:
            _DIR_READY.clear()
        return
    job_str = str(job_id)
    for path in list(_SNAPSHOT_REVISIONS):
        if Path(path).parent.name == job_str:
            del _SNAPSHOT_REVISIONS[path]
    keys_to_remove = [k for k in _STATE_CACHE if k[0] == job_str]
    for k in keys_to_remove:
        _STATE_CACHE.pop(k, None)
        _STATE_REPLAY.pop(k, None)


def _ensure_job_dir(output_dir: Path, job_id: str) -> Path:
    """Return the job directory, creating it at most once per process.

    The directory is only ever removed out from under us by an external actor
    (a test cleaning its tmpdir), and ``_write_text`` re-creates it and retries
    once when that happens, so the cached hint can never turn a recoverable
    situation into a failed save.
    """
    key = (str(output_dir), str(job_id))
    with _DIR_READY_LOCK:
        if key in _DIR_READY:
            return output_dir / str(job_id)
    d = output_dir / str(job_id)
    d.mkdir(parents=True, exist_ok=True)
    with _DIR_READY_LOCK:
        _DIR_READY.add(key)
    return d


def _write_bytes(path: Path, payload: bytes) -> None:
    """Write ``payload`` to ``path``, recovering if the directory vanished."""
    try:
        path.write_bytes(payload)
    except OSError as exc:
        from folith.workflow_errors import raise_if_fatal
        raise_if_fatal(exc, path.parent.name)
        with _DIR_READY_LOCK:
            _DIR_READY.discard((str(path.parent.parent), str(path.parent.name)))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)


def _get_output_dir(output_dir: Optional[Path] = None) -> Path:
    if output_dir is not None:
        return Path(output_dir)
    import core
    return Path(core.OUTPUT_DIR)


def get_job_state_path(job_id: str, output_dir: Optional[Path] = None) -> Path:
    return _get_output_dir(output_dir) / str(job_id) / "state.json"


def get_job_summary_path(job_id: str, output_dir: Optional[Path] = None) -> Path:
    return _get_output_dir(output_dir) / str(job_id) / "summary.json"


#: Lists longer than this are encoded in slices of this many items.
_COOPERATIVE_CHUNK = 256


def _encode_part(value: Any, depth: int) -> List[str]:
    """JSON text of ``value`` as pieces, yielding the GIL between large pieces."""
    if depth > 0 and isinstance(value, dict) and len(value) > 1:
        pieces = ["{"]
        for position, (key, item) in enumerate(value.items()):
            if position:
                pieces.append(",")
            # The stdlib encodes the key (including non-str keys) and separator.
            head = json.dumps({key: None}, **_COMPACT_JSON)
            pieces.append(head[1:-5])  # '"key":'  (strip "{" and "null}")
            pieces.extend(_encode_part(item, depth - 1))
        pieces.append("}")
        return pieces
    if depth > 0 and isinstance(value, list) and len(value) > _COOPERATIVE_CHUNK:
        pieces = ["["]
        for start in range(0, len(value), _COOPERATIVE_CHUNK):
            if start:
                pieces.append(",")
            pieces.append(json.dumps(value[start:start + _COOPERATIVE_CHUNK],
                                     **_COMPACT_JSON)[1:-1])
            time.sleep(0)  # let the GUI thread run between slices
        pieces.append("]")
        return pieces
    text = json.dumps(value, **_COMPACT_JSON)
    time.sleep(0)
    return [text]


def encode_state(state: Dict[str, Any]) -> str:
    """``json.dumps(state, **COMPACT_JSON)``, byte for byte.

    The C encoder never releases the GIL, so dumping a book-length state (tens of
    MB) on a worker thread froze the GUI thread for the whole encode, during
    every pipeline snapshot and every saved edit.  Off the main thread the state
    is encoded in pieces (top-level and second-level keys, long lists in slices)
    with a GIL release between them; the output is identical.
    """
    if threading.current_thread() is threading.main_thread() or not isinstance(state, dict):
        return json.dumps(state, **_COMPACT_JSON)
    return "".join(_encode_part(state, depth=2))


def _isolated_copy(state: Dict[str, Any]) -> Dict[str, Any]:
    """调用方拿到的独立副本：语义同 ``copy.deepcopy``，但快约 3 倍。

    状态是从 JSON 读出来的纯数据，pickle 往返与 deepcopy 等价（同样保留共享引用）。
    大文档的状态有几 MB（整本书的版面 IR），界面每次刷新都要拿一份；deepcopy 在
    这里实测要 0.2–0.6 秒，是工作台卡顿的一部分。遇到不能 pickle 的值时退回 deepcopy。
    """
    try:
        return pickle.loads(pickle.dumps(state, pickle.HIGHEST_PROTOCOL))
    except Exception:  # noqa: BLE001 - 退回到原来的做法
        return copy.deepcopy(state)


def _read_stamp_iso(signature: Optional[Tuple[str, int, int, int, int]]) -> Optional[str]:
    """Deterministic "when the persisted state last changed" stamp for read paths.

    Read-only normalization must not stamp the wall clock: two reads of the same
    files seconds apart would then disagree (a second boundary is enough), and
    callers reasonably compare loaded states for equality (W-74/C-113).  The
    newest of the snapshot/journal mtimes is stable for a given pair of files and
    is the closest persisted answer to "when did this become stale".
    """
    if not signature:
        return None
    nanoseconds = max(int(signature[1] or 0), int(signature[3] or 0))
    if nanoseconds <= 0:
        return None
    return datetime.fromtimestamp(
        nanoseconds / 1e9, timezone.utc).isoformat(timespec="seconds")


def state_signature(
    job_id: str, output_dir: Optional[Path] = None,
) -> Optional[Tuple[str, int, int, int, int]]:
    """``(job_id, state mtime, state size, journal mtime, journal size)``.

    Changes whenever the persisted state or its journal does; ``None`` when the
    job has no state file.  Two stats, no read.
    """
    try:
        stat = stat_shared(get_job_state_path(job_id, output_dir=output_dir))
    except OSError:
        return None
    try:
        # Same retry as the state file: on Windows a scanner can hold a freshly
        # replaced journal for a moment, and a bare ``stat`` would report "no
        # change" for a file that just changed (#441).
        jstat = stat_shared(state_journal.journal_path(job_id, output_dir=output_dir))
        journal_signature = (jstat.st_mtime_ns, jstat.st_size)
    except OSError:
        journal_signature = (0, 0)
    return (str(job_id), stat.st_mtime_ns, stat.st_size,
            journal_signature[0], journal_signature[1])


def _journal_probe(job_id: str, output_dir: Optional[Path] = None):
    """``(identity, mtime_ns, size, unknown)`` for the journal.

    ``(0, 0)`` is a *claim* that the journal has no bytes.  That claim is only
    safe when the file is really gone -- and only ``stat_shared`` can say so,
    because on Windows a scanner holds a freshly replaced journal for a moment.
    Everything else is ``unknown``: the loader then reads the journal to EOF
    instead of bounding the replay at a size it could not read (#441).
    """
    path = state_journal.journal_path(job_id, output_dir=output_dir)
    try:
        jstat = stat_shared(path)
    except FileNotFoundError:
        return None, 0, 0, False
    except OSError:
        return None, None, None, True
    return (jstat.st_dev, jstat.st_ino), jstat.st_mtime_ns, jstat.st_size, False


def _snapshot_file_signature(stat):
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)


def snapshot_revision(job_id: str, output_dir: Optional[Path] = None) -> Optional[int]:
    """Return the persisted snapshot generation; legacy snapshots are generation 0.

    A cached state with the same snapshot signature already carries this value.
    Only a cold check needs to parse the snapshot. The caller holds the existing
    state transaction or worker lifetime lock across check and replacement.
    """
    path = get_job_state_path(job_id, output_dir=output_dir)
    try:
        stat = stat_shared(path)
    except FileNotFoundError:
        return None
    signature = (str(job_id), stat.st_mtime_ns, stat.st_size)
    with _STATE_CACHE_LOCK:
        written = _SNAPSHOT_REVISIONS.get(str(path.absolute()))
        if written is not None and written[0] == _snapshot_file_signature(stat):
            return written[1]
        for key, state in _STATE_CACHE.items():
            metadata = _STATE_REPLAY.get(key)
            if key[:3] == signature and metadata and metadata[0] == str(path.absolute()):
                return int(state.get("snapshot_revision") or 0)
    with profiler.span("snapshot_revision_read", job_id=job_id):
        raw = json.loads(read_shared_text(path))
    return int(raw.get("snapshot_revision") or 0)


def load_job_state_view(job_id: str, keys, output_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Return a read-only projection of the cached state (#514/A3).

    Unlike :func:`load_job_state_cached` this never pickle-round-trips a
    30 MB state: it copies only the requested top-level keys.  Callers must not
    mutate nested values -- the returned lists/dicts are shared with the cached
    canonical state.  Use this only for read-only consumers (project digests,
    the home list); every write path must keep using the isolated copy.
    """
    signature = state_signature(job_id, output_dir=output_dir)
    if signature is not None:
        with _STATE_CACHE_LOCK:
            cached = _STATE_CACHE.get(signature)
            if isinstance(cached, dict):
                return {key: cached[key] for key in keys if key in cached}
    # Cold path: fall back to the normal loader (one isolated copy).
    state = load_job_state_cached(job_id, output_dir=output_dir)
    if not isinstance(state, dict):
        return None
    return {key: state[key] for key in keys if key in state}


def load_job_state_cached(
    job_id: str,
    output_dir: Optional[Path] = None,
    force_reload: bool = False,
) -> Optional[Dict[str, Any]]:
    """Load job state with safe file signature caching and caller isolation.

    Returns a deepcopy of the normalized state to guarantee caller mutations
    cannot corrupt the cached internal representation.
    """
    # The GUI poll and worker callbacks can load/invalidate concurrently. Keep
    # the state and its byte offset paired throughout an incremental load.
    with _STATE_CACHE_LOCK:
        return _load_job_state_cached(job_id, output_dir, force_reload)


def _load_job_state_cached(job_id, output_dir, force_reload):
    p = get_job_state_path(job_id, output_dir=output_dir)
    signature = state_signature(job_id, output_dir=output_dir)
    if signature is None:
        return None
    # Probe the journal once, before anything may be served from the cache: a
    # journal we cannot read is not an empty journal (#441).
    (journal_identity, journal_mtime_ns, journal_size,
     journal_unknown) = _journal_probe(job_id, output_dir)
    if not journal_unknown:
        # Key the cache on the journal values we actually read.  ``signature``
        # carries a second stat of the same file, and on Windows that second
        # stat can be the one that fails: never let it bound the replay.
        signature = (signature[0], signature[1], signature[2],
                     journal_mtime_ns, journal_size)

    if not force_reload and signature in _STATE_CACHE and not journal_unknown:
        _STATS["cache_hits"] += 1
        profiler.count("load_job_state_cache_hit")
        # Move to end for LRU
        _STATE_CACHE.move_to_end(signature)
        return _isolated_copy(_STATE_CACHE[signature])

    _STATS["cache_misses"] += 1
    profiler.count("load_job_state_cache_miss")

    with profiler.span("load_job_state_disk", job_id=job_id):
        import core
        from folith import delivery as _delivery
        from folith import state_migration as _state_migration
        from folith import translation_evidence as _translation_evidence

        identity = journal_identity
        path = str(p.absolute())
        state, offset = None, 0
        if not force_reload and not journal_unknown:
            for previous, metadata in _STATE_REPLAY.items():
                previous_path, previous_identity, previous_offset = metadata
                if (previous[:3] == signature[:3] and previous_path == path
                        and previous[4] <= signature[4]
                        and previous_offset <= signature[4]
                        and (previous_identity == identity or previous[4] == 0)):
                    state = _isolated_copy(_STATE_CACHE[previous])
                    offset = previous_offset
                    break
        if state is None:
            _STATS["disk_reads"] += 1
            profiler.count("load_job_state_disk_read")
            try:
                raw = json.loads(read_shared_text(p))
            except Exception:
                return None
            state = _delivery.normalize_state_findings(_state_migration.migrate_state(raw))
            state.setdefault("snapshot_revision", 0)
        # The journal holds every translation batch committed after this
        # snapshot.  Replaying it here -- before the reconcile steps, which
        # compare against the current pairs -- is what makes a crash cost
        # replay instead of re-translation.  It is pure I/O and never calls a
        # model. Cached loads resume at the last complete line instead of
        # parsing the book's full journal again for every new batch.
        report = state_journal.replay_from(
            job_id, state, offset, output_dir=output_dir,
            end_offset=None if journal_unknown else signature[4])
        # Read-only normalization: stamp "stale since" from the persisted file
        # mtimes, never from the wall clock (two reads of the same state must
        # agree; W-74/C-113 gate flake: stale_at differed by one second).
        _translation_evidence.reconcile_runtime_review_truth(
            state, stale_at=_read_stamp_iso(signature))
        state = core._reconcile_final_delivery_snapshot(job_id, state)

        if journal_unknown:
            # This read happened without a usable journal signature, so no key
            # can describe it: caching it would hand the next caller a state
            # whose bounds were never established. Serve this one and move on.
            return _isolated_copy(state)

        # Store in LRU cache.  Only the newest signature of a job is worth
        # keeping: every save or journal append makes the older ones stale,
        # and each holds a full copy of the state.
        for stale in [k for k in _STATE_CACHE if k[0] == signature[0]]:
            del _STATE_CACHE[stale]
            _STATE_REPLAY.pop(stale, None)
        if len(_STATE_CACHE) >= _STATE_CACHE_MAX_ENTRIES:
            evicted, _ = _STATE_CACHE.popitem(last=False)
            _STATE_REPLAY.pop(evicted, None)
        _STATE_CACHE[signature] = state
        if not report["gap"]:
            _STATE_REPLAY[signature] = (path, identity, report["byte_offset"])

        return _isolated_copy(state)


def save_job_state_atomic(
    job_id: str,
    state: Dict[str, Any],
    output_dir: Optional[Path] = None,
) -> None:
    """Atomically save state.json and update the derived summary.json.

    ``state.json`` stays the single authoritative complete task snapshot; this
    function only decides *how* that snapshot reaches the disk.  The work is
    split into named sub-phases (see ``folith.persistence_profiler``) so
    the cost of a save can be attributed instead of guessed.
    """
    import core
    from folith import delivery as _delivery
    from folith import persistence_profiler as _pprof
    from folith import translation_evidence as _translation_evidence

    _pprof.count_save()

    # Resolving and creating the write target is idempotent and independent of
    # the reconcile results, so it runs first: that keeps every phase below a
    # pure function of already-prepared inputs.
    with _pprof.phase("state_pre_reconcile"):
        d = _ensure_job_dir(_get_output_dir(output_dir), job_id)
        # #514: persist the approved-state identity once, so the home list can
        # compare it with the snapshot manifest without re-reading a 30 MB state.
        from folith import snapshots as _snapshots
        state["translation_state_identity"] = _snapshots.state_identity(state)

    with _pprof.phase("review_truth_reconcile") as sink:
        _translation_evidence.reconcile_runtime_review_truth(state)
        sink.traversed(len(state.get("review_evidence") or []))

    with _pprof.phase("finding_normalization") as sink:
        _delivery.normalize_state_findings(state)
        sink.traversed(len(state.get("findings") or []))

    with _pprof.phase("delivery_snapshot_reconcile"):
        core._reconcile_final_delivery_snapshot(job_id, state)

    tmp = d / f"state.json.{uuid.uuid4().hex}.tmp"
    dest = d / "state.json"
    with _pprof.phase("json_serialization") as sink:
        # Encode once here and hand the bytes to the writer: the UTF-8 pass is
        # part of serialization, and doing it twice would be pure waste on a
        # multi-megabyte payload.
        encoded = encode_state(state).encode("utf-8")
        sink.serialized(len(encoded))
    try:
        with _pprof.phase("state_file_write") as sink:
            _write_bytes(tmp, encoded)
            sink.written(len(encoded))
        with _pprof.phase("atomic_replace"):
            # Capture the temporary file's identity before replacement. A
            # post-replace stat could accidentally identify a newer writer's
            # file as ours when this low-level API is called without a lock.
            written_signature = _snapshot_file_signature(tmp.stat())
            replace_file(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)

    # Invalidate cache for this job_id so next read picks up the new file stat
    with _pprof.phase("cache_invalidation"):
        with _STATE_CACHE_LOCK:
            invalidate_cache(job_id)
            _SNAPSHOT_REVISIONS[str(dest.absolute())] = (
                written_signature, int(state.get("snapshot_revision") or 0))
            if len(_SNAPSHOT_REVISIONS) > _STATE_CACHE_MAX_ENTRIES:
                _SNAPSHOT_REVISIONS.popitem(last=False)

    # Derived read-model: save summary.json during this write path
    try:
        save_job_summary(job_id, state, output_dir=output_dir)
    except Exception:
        pass


def build_job_summary(job_id: str, state: Dict[str, Any]) -> Dict[str, Any]:
    """Extract a lightweight read-model dictionary from a full job state."""
    import core
    state = state if isinstance(state, dict) else {}
    pairs = state.get("pairs") or []
    paras = state.get("paras") or []
    seg_count = len(pairs) if pairs else len(paras)
    delivery = state.get("delivery") or {}
    findings = delivery.get("findings") or []
    runtime = state.get("runtime") or {}
    progress_info = state.get("progress") or ""

    runtime_status = runtime.get("status")
    if not runtime_status or runtime_status == "idle":
        runtime_status = "idle" if core._runtime_business_complete(state) else "idle_incomplete"

    from folith.application.task_attention import summary as attention_summary

    return {
        **attention_summary(job_id, state),
        "status_label": core.task_status_label(state),
        "job_id": str(job_id),
        "filename": str(state.get("filename") or ""),
        "project_id": state.get("project_id"),
        "target_lang": state.get("target_lang") or "zh",
        "stage": state.get("academic_stage") or state.get("stage") or "translation",
        "updated_at": state.get("updated_at") or state.get("created_at") or "",
        "created_at": state.get("created_at") or "",
        "runtime_status": runtime_status,
        "progress": progress_info,
        "progress_label": core.progress_label(state),
        "segment_count": seg_count,
        "progress_percent": (min(100, round(100 * sum(bool(str(pair.get("target") or "").strip())
                                                     for pair in pairs) / max(len(paras), len(pairs))))
                             if pairs else None),
        "review_count": len(findings),
        "translation_state_identity": state.get("translation_state_identity"),
        "delivery_status": state.get("delivery_status"),
    }


def save_job_summary(
    job_id: str,
    state: Dict[str, Any],
    output_dir: Optional[Path] = None,
) -> None:
    """Atomically write summary.json for a job during a mutation path."""
    from folith import persistence_profiler as _pprof

    with _pprof.phase("summary_build"):
        summary = build_job_summary(job_id, state)
    _write_job_summary(job_id, summary, output_dir)


def update_job_summary_progress(job_id: str, state: Dict[str, Any],
                                translated_count: int,
                                output_dir: Optional[Path] = None) -> None:
    """Refresh only the volatile card fields after a durable batch append.

    The commit path already knows the translated count; rebuilding the full
    attention/findings/entity summary or recounting all pairs per batch would
    make this small read model quadratic too.
    """
    import core
    summary = load_job_summary(job_id, output_dir)
    if summary is None:
        summary = build_job_summary(job_id, state)
    total = max(len(state.get("paras") or []), len(state.get("pairs") or []))
    summary.update(segment_count=total,
                   progress_percent=min(100, round(100 * translated_count / total)) if total else None,
                   progress_label=core.progress_label(state))
    _write_job_summary(job_id, summary, output_dir)


def _write_job_summary(job_id, summary, output_dir):
    from folith import persistence_profiler as _pprof
    d = _ensure_job_dir(_get_output_dir(output_dir), job_id)
    with _pprof.phase("summary_serialization") as sink:
        encoded = json.dumps(summary, **_COMPACT_JSON).encode("utf-8")
        sink.serialized(len(encoded))
    with _pprof.phase("summary_write") as sink:
        tmp = d / f"summary.json.{uuid.uuid4().hex}.tmp"
        try:
            _write_bytes(tmp, encoded)
            sink.written(len(encoded))
            replace_file(tmp, d / "summary.json")
        finally:
            tmp.unlink(missing_ok=True)


def load_job_summary(
    job_id: str,
    output_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Read summary.json if available; returns None if missing."""
    p = get_job_summary_path(job_id, output_dir=output_dir)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_job_summaries(output_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """List lightweight summaries for all jobs.

    STRICT INVARIANT: This is a read path. If summary.json is missing for a job,
    it falls back to reading state.json in-memory without creating any files on disk.
    """
    out = _get_output_dir(output_dir)
    summaries: List[Dict[str, Any]] = []
    if not out.is_dir():
        return summaries

    for d in sorted(out.iterdir()):
        if not d.is_dir():
            continue
        job_id = d.name
        summary_path = d / "summary.json"
        if summary_path.is_file():
            try:
                data = json.loads(summary_path.read_text(encoding="utf-8"))
                summaries.append(data)
                profiler.count("summary_cache_hit")
                continue
            except Exception:
                pass

        # Fallback to state.json if summary.json missing (DO NOT WRITE TO DISK)
        state_path = d / "state.json"
        if state_path.is_file():
            state = load_job_state_cached(job_id, output_dir=out)
            if state is not None:
                summary = build_job_summary(job_id, state)
                summaries.append(summary)
                profiler.count("summary_fallback_miss")

    return summaries


def read_runtime_view(
    job_id: str,
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Lightweight read-only view of a job's runtime status.

    Reads only lightweight artifacts (`runtime.json` and optionally `summary.json`),
    avoiding the overhead of loading, migrating, and reconciling full `state.json`.
    Includes `state_revision` (mtime_ns) to allow caller fragments to detect
    business state updates.
    """
    import core
    runtime = core.load_runtime_state(job_id) or {}
    if runtime.get("status") in core.RUNTIME_ACTIVE_STATUSES:
        # Keep lease/worker reconciliation without loading the full document.
        runtime = core.get_job_runtime_status(job_id, state={})
    summary = load_job_summary(job_id, output_dir=output_dir)

    state_p = get_job_state_path(job_id, output_dir=output_dir)
    try:
        state_mtime_ns = state_p.stat().st_mtime_ns
    except OSError:
        state_mtime_ns = 0

    status = runtime.get("status")
    if not status or status == "idle":
        if summary and summary.get("runtime_status"):
            status = summary.get("runtime_status")
        else:
            state = load_job_state_cached(job_id, output_dir=output_dir)
            if state:
                status = "idle" if core._runtime_business_complete(state) else "idle_incomplete"
            else:
                status = "idle"

    labels = {
        "resume_requested": "正在恢复任务",
        "queued": "正在恢复任务",
        "starting": "正在恢复任务",
        "running": "正在运行",
        "pausing": "正在暂停",
        "paused": "已暂停",
        "waiting_external": "正在运行",
        "stalled": "暂无运行信号",
        "interrupted": "上次运行已中断",
        "failed": "当前步骤失败",
        "cancelling": "正在取消",
        "cancelled": "任务已取消",
        "completed": "已完成",
        "idle_incomplete": "未完成",
        "waiting_manual": "待术语确认",
        "idle": "空闲",
    }
    status_label = labels.get(status, status)
    stage_label = runtime.get("stage") or runtime.get("phase_label") or (
        summary.get("stage") if summary else "任务处理"
    )
    operation_label = runtime.get("operation_label") or runtime.get("operation") or "正在执行"

    completed = int(runtime.get("completed_units") or 0)
    total = int(runtime.get("total_units") or 0)
    if total == 0 and summary:
        total = int(summary.get("segment_count") or 0)

    events = runtime.get("events") or []

    return {
        "job_id": str(job_id),
        "status": status,
        "runtime_status": status,
        "status_label": status_label,
        "headline_status": status_label,
        "stage_label": stage_label,
        "pipeline_stage": stage_label,
        "operation_label": operation_label,
        "operation_detail": runtime.get("phase_label") or "",
        "detail": runtime.get("last_event") or runtime.get("error") or "",
        "progress_done": completed,
        "progress_total": total,
        "runtime": runtime,
        "state_revision": state_mtime_ns,
        "events": events,
    }
