"""Authoritative state storage repository and derived summary read-model.

Architectural guarantees:
1. `state.json` is the commit point for its referenced, immutable source layout.
2. `load_job_state` employs a file signature cache (mtime_ns, size) to eliminate
   expensive repeated disk parsing and migration while auto-invalidating on atomic replace.
3. Mutable callers get isolated snapshots. Read-only projections borrow cache data.
4. `summary.json` is a lightweight derived read model written ONLY during mutation paths.
5. Plain reads never migrate on disk. Opening a task explicitly can migrate it
   under the existing job mutation and worker locks.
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
from folith.job_ids import InvalidJobIdError, validate_job_id
from folith.storage import cold_state, json_codec, persistence_guard, state_journal
from folith.storage.atomic_file import read_shared_bytes, replace_file, stat_shared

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

COMPACT_JSON = json_codec.COMPACT_JSON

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
        cold_state.invalidate(job_id)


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
    safe_id = validate_job_id(job_id)
    key = (str(output_dir), safe_id)
    with _DIR_READY_LOCK:
        if key in _DIR_READY:
            return output_dir / safe_id
    d = output_dir / safe_id
    d.mkdir(parents=True, exist_ok=True)
    with _DIR_READY_LOCK:
        _DIR_READY.add(key)
    return d


def job_dir(output_dir: Path, job_id: str) -> Path:
    """Return the task directory for a validated task ID."""
    return output_dir / validate_job_id(job_id)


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
    return _get_output_dir(output_dir) / validate_job_id(job_id) / "state.json"


def get_job_summary_path(job_id: str, output_dir: Optional[Path] = None) -> Path:
    return _get_output_dir(output_dir) / validate_job_id(job_id) / "summary.json"


#: Lists longer than this are encoded in slices of this many items.
_COOPERATIVE_CHUNK = 256


def _encode_part(value: Any, depth: int, cooperate: bool) -> List[bytes]:
    """Encode key groups and list slices so long worker saves yield the GIL."""
    if depth > 0 and isinstance(value, dict) and len(value) > 1:
        pieces = [b"{"]
        for position, (key, item) in enumerate(value.items()):
            if position:
                pieces.append(b",")
            # The stdlib preserves the conversion of JSON-compatible non-str keys.
            head = json.dumps({key: None}, **COMPACT_JSON).encode("utf-8")
            pieces.append(head[1:-5])  # '"key":' (strip "{" and "null}")
            pieces.extend(_encode_part(item, depth - 1, cooperate))
        pieces.append(b"}")
        return pieces
    if depth > 0 and isinstance(value, list) and len(value) > _COOPERATIVE_CHUNK:
        pieces = [b"["]
        for start in range(0, len(value), _COOPERATIVE_CHUNK):
            if start:
                pieces.append(b",")
            pieces.append(json_codec.dumps(value[start:start + _COOPERATIVE_CHUNK])[1:-1])
            if cooperate:
                time.sleep(0)
        pieces.append(b"]")
        return pieces
    encoded = json_codec.dumps(value)
    if cooperate:
        time.sleep(0)
    return [encoded]


def encode_state_bytes(state: Dict[str, Any]) -> bytes:
    """Write the same compact JSON schema and values, with legacy fallback.

    Both encoders hold the GIL. Short pieces keep worker saves cooperative and
    limit a fallback (such as a legacy NaN) to the affected piece.
    """
    cooperate = threading.current_thread() is not threading.main_thread()
    if not isinstance(state, dict) or (not cooperate and json_codec.orjson is None):
        return json_codec.dumps(state)
    return b"".join(_encode_part(state, depth=2, cooperate=cooperate))


def encode_state(state: Dict[str, Any]) -> str:
    return encode_state_bytes(state).decode("utf-8")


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
    except (OSError, InvalidJobIdError):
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


def _snapshot_header(path: Path):
    """Read a persisted revision and layout reference once per file identity."""
    try:
        signature = _snapshot_file_signature(stat_shared(path))
    except FileNotFoundError:
        return None, 0, None, False
    key = str(path.absolute())
    with _STATE_CACHE_LOCK:
        cached = _SNAPSHOT_REVISIONS.get(key)
        if cached is not None and cached[0] == signature:
            return cached
        for cache_key, state in _STATE_CACHE.items():
            metadata = _STATE_REPLAY.get(cache_key)
            if cache_key[:3] == (path.parent.name, signature[2], signature[3]) \
                    and metadata and metadata[0] == key:
                return (signature, int(state.get("snapshot_revision") or 0),
                        cold_state.reference(state), cold_state.VERSION_KEY in state)
    with profiler.span("snapshot_revision_read", job_id=path.parent.name):
        raw = json_codec.loads(read_shared_bytes(path), utf8_only=True)
        return (signature, int(raw.get("snapshot_revision") or 0),
                cold_state.reference(raw), cold_state.VERSION_KEY in raw)


def snapshot_revision(job_id: str, output_dir: Optional[Path] = None) -> Optional[int]:
    """Return the persisted snapshot generation; legacy snapshots are generation 0."""
    try:
        path = get_job_state_path(job_id, output_dir)
    except InvalidJobIdError:
        return None
    signature, revision, _, _ = _snapshot_header(path)
    return revision if signature is not None else None


def _read_projected(job_id, output_dir, *, force_reload=False, include_layout=True):
    try:
        path = get_job_state_path(job_id, output_dir)
    except InvalidJobIdError:
        return None
    state = _load_job_state(job_id, output_dir, force_reload)
    if state is None:
        return None
    try:
        return cold_state.project(path.parent, state, include_layout=include_layout)
    except cold_state.ColdStateError:
        # Writers may reclaim an old generation after this reader opened
        # state.json. Retry against the current commit before diagnosing damage.
        current = _load_job_state(job_id, output_dir, force_reload=True)
        if current is not None and cold_state.reference(current) != cold_state.reference(state):
            return cold_state.project(path.parent, current, include_layout=include_layout)
        raise


def load_job_state_view(
    job_id: str, keys=None, output_dir: Optional[Path] = None, *, include_layout=True,
) -> Optional[Dict[str, Any]]:
    """Borrow a read-only projection. Only layout keys require the sidecar."""
    with _STATE_CACHE_LOCK:
        if keys is not None:
            keys = tuple(keys)
            include_layout = include_layout and any(
                key in ("extraction_report", "segment_source_spans", "segment_source_marks")
                for key in keys)
        state = _read_projected(job_id, output_dir, include_layout=include_layout)
        if state is None or keys is None:
            return state
        return {key: state[key] for key in keys if key in state}


def load_job_state_cached(
    job_id: str,
    output_dir: Optional[Path] = None,
    force_reload: bool = False,
    *,
    include_layout: bool = True,
) -> Optional[Dict[str, Any]]:
    """Load an isolated state, hydrating source layout only when requested."""
    with _STATE_CACHE_LOCK:
        state = _read_projected(job_id, output_dir, force_reload=force_reload,
                                include_layout=include_layout)
        return None if state is None else _isolated_copy(state)


JOB_STATE_CORRUPT_MESSAGE = "任务状态文件已损坏，任务没有启动，原文件已保留。"
JOB_STATE_UNREADABLE_MESSAGE = "任务状态文件无法读取，任务没有启动，原文件已保留。"


class JobStateCorruptError(ValueError):
    """``state.json`` exists but its content cannot be parsed; keep it intact."""


def _job_state_read_error(exc):
    message = JOB_STATE_UNREADABLE_MESSAGE
    cls = type(exc) if isinstance(exc, OSError) else OSError
    try:
        return cls(message)
    except TypeError:
        return OSError(message)


def load_job_state_for_write(
    job_id: str,
    output_dir: Optional[Path] = None,
    *,
    loader=None,
) -> Optional[Dict[str, Any]]:
    """Strict read for writers that may create or resume a task snapshot.

    A missing ``state.json`` is a new task (``None``).  A read failure or corrupt
    content raises without renaming, rewriting or replacing the original file.
    """
    path = get_job_state_path(job_id, output_dir=output_dir)
    try:
        raw = persistence_guard.read_existing_json_for_write(
            path,
            loads=lambda payload: json_codec.loads(payload, utf8_only=True),
            validate=lambda value: isinstance(value, dict))
    except persistence_guard.ContentCorrupt as exc:
        raise JobStateCorruptError(JOB_STATE_CORRUPT_MESSAGE) from exc
    except OSError as exc:
        raise _job_state_read_error(exc) from exc
    if loader is not None:
        state = loader(job_id)
        if state is not None:
            return state
        if raw is persistence_guard.MISSING:
            return None
        raise OSError(JOB_STATE_UNREADABLE_MESSAGE)
    if raw is persistence_guard.MISSING:
        return None
    state = load_job_state_cached(job_id, output_dir=output_dir)
    if state is not None:
        return state
    raise OSError(JOB_STATE_UNREADABLE_MESSAGE)


def materialize_layout(job_id: str, view: dict) -> dict:
    """Borrow source layout matching a workbench projection, on demand."""
    path = get_job_state_path(job_id)
    try:
        return cold_state.materialize(path.parent, view)
    except cold_state.ColdStateError as exc:
        _, _, current, _ = _snapshot_header(path)
        previous, _ = view[cold_state.VIEW_KEY]
        if current != previous:
            raise cold_state.ColdStateError("任务布局已更新，请刷新任务后重试。") from exc
        raise


def migrate_source_layout(job_id: str) -> None:
    """Move an idle legacy snapshot's layout, keeping its revision and journal."""
    from folith.engine import locks
    from folith.store_lock import StoreLockTimeout

    with _STATE_CACHE_LOCK:
        state = _load_job_state(job_id, None, force_reload=False)
        if (not state or cold_state.VERSION_KEY in state
                or not cold_state.split(state)[1]):
            return
    path = get_job_state_path(job_id)
    try:
        with locks.job_state_mutation_lock(job_id, timeout=0):
            lock = locks.acquire_worker_lock_or_settle(job_id, status="", timeout=0)
            if lock is None:
                return  # the owning worker can split its next full snapshot
            try:
                try:
                    original = read_shared_bytes(path)
                except FileNotFoundError:
                    return
                raw = json_codec.loads(original, utf8_only=True)
                if not isinstance(raw, dict) or cold_state.VERSION_KEY in raw:
                    return
                hot, layout = cold_state.split(raw)
                if not layout:
                    return
                cold_state.retain_legacy(path, original, state_journal.journal_path(job_id))
                ref = cold_state.store(path.parent, layout, None, encode_state_bytes)
                hot.update({cold_state.VERSION_KEY: cold_state.VERSION, cold_state.REFERENCE_KEY: ref})
                cold_state.publish(path, encode_state_bytes(hot), snapshot=True)
                invalidate_cache(job_id)
            finally:
                lock.close()
    except StoreLockTimeout:
        return  # the task is already being changed; the current snapshot stays readable


def _load_job_state(job_id, output_dir, force_reload):
    try:
        p = get_job_state_path(job_id, output_dir=output_dir)
    except InvalidJobIdError:
        return None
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
        return _STATE_CACHE[signature]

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
                raw = json_codec.loads(read_shared_bytes(p), utf8_only=True)
            except Exception:
                return None
            if isinstance(raw, dict):
                cold_state.reference(raw)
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
        if isinstance(state.get("tabular"), dict):
            from folith.tabular.pipeline import annotate_loaded_state_integrity
            src_path = p.parent / "source.bin"
            src_bytes = read_shared_bytes(src_path) if src_path.exists() else None
            annotate_loaded_state_integrity(state, file_bytes=src_bytes)
        if state.get("delivery_status") == "final":
            # Keep historical snapshot hashes over the full logical state.
            full = cold_state.project(p.parent, state, include_layout=True)
            core._reconcile_final_delivery_snapshot(job_id, full)
            if full.get("delivery_status") != "final":
                for key in ("delivery_status", "delivery_approved_by_human", "delivery_approval", "stage"):
                    if key in full:
                        state[key] = full[key]

        if journal_unknown:
            # This read happened without a usable journal signature, so no key
            # can describe it: caching it would hand the next caller a state
            # whose bounds were never established. Serve this one and move on.
            return state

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

        return state


def save_job_state_atomic(
    job_id: str,
    state: Dict[str, Any],
    output_dir: Optional[Path] = None,
) -> tuple[bool, Optional[Tuple[str, int, int, int, int]]]:
    """Atomically save state.json and update the derived summary.json.

    ``state.json`` stays the single authoritative complete task snapshot; this
    function only decides *how* that snapshot reaches the disk.  The work is
    split into named sub-phases (see ``folith.persistence_profiler``) so
    the cost of a save can be attributed instead of guessed.

    Returns ``(durable, written_signature)``.  ``durable=False`` means the
    snapshot was replaced but its directory could not be synced; the caller
    must keep the journal.  ``written_signature`` is captured from the file we
    just wrote (never from a later stat of ``state.json`` / journal), so it
    still names *our* revision even if another writer lands immediately after
    this function returns.  Its journal part is ``(0, 0)`` because rotation
    runs in the caller after this low-level write; it matches the on-disk
    ``state_signature`` only when the journal is absent after the save.  Any
    retained/newer journal or newer state writer makes hint validation fall
    back to the authoritative load instead of overwriting it.
    """
    import core
    from folith import delivery as _delivery
    from folith import persistence_profiler as _pprof
    from folith import translation_evidence as _translation_evidence

    if cold_state.is_view_or_cold(state):
        raise cold_state.ColdStateError("不能保存省略布局数据的工作台视图或原始快照。")

    from folith import concept_cards as _concept_cards
    _concept_cards.refresh_decisions_backup(state)

    _pprof.count_save()

    # Resolving and creating the write target is idempotent and independent of
    # the reconcile results, so it runs first: that keeps every phase below a
    # pure function of already-prepared inputs.
    with _pprof.phase("state_pre_reconcile"):
        d = _ensure_job_dir(_get_output_dir(output_dir), job_id)
        # #514: persist the approved-state identity once, so the home list can
        # compare it with the snapshot manifest without re-reading a 30 MB state.
        from folith import snapshots as _snapshots
        # Canonical hashing walks the complete state (tens of MB).  Only a
        # task with a frozen delivery snapshot ever compares this value; for
        # ordinary draft saves computing it was pure repeated work on the save
        # path.  A final claim still computes it so a snapshot-less/manual
        # final state keeps the old contract.
        if (state.get("delivery_status") == "final"
                or _snapshots.snapshot_root(d).is_dir()
                or not isinstance(state.get("translation_state_identity"), str)
                or not state.get("translation_state_identity")):
            # Preserve the legacy field contract (always a non-empty string),
            # computing it once for a fresh task; ordinary subsequent draft
            # saves keep their previous value until a snapshot/final save needs
            # the canonical hash again.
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
        hot, layout = cold_state.split(state)
        signature, _, previous_ref, already_split = _snapshot_header(dest)
        if previous_ref is not None:
            cold_state.load(d, previous_ref)
        ref = None
        if layout:
            if signature is not None and not already_split:
                cold_state.retain_legacy(dest, read_shared_bytes(dest),
                                         state_journal.journal_path(job_id, output_dir))
            ref = cold_state.store(d, layout, previous_ref, encode_state_bytes)
        versioned = already_split or ref is not None
        if versioned:
            hot.update({cold_state.VERSION_KEY: cold_state.VERSION, cold_state.REFERENCE_KEY: ref})
        encoded = encode_state_bytes(hot)
        sink.serialized(len(encoded))
    try:
        with _pprof.phase("state_file_write") as sink:
            if versioned:
                cold_state.write_durable(tmp, encoded)
            else:
                _write_bytes(tmp, encoded)
            sink.written(len(encoded))
        with _pprof.phase("atomic_replace"):
            # Capture the temporary file's identity before replacement. A
            # post-replace stat could accidentally identify a newer writer's
            # file as ours when this low-level API is called without a lock.
            written_signature = _snapshot_file_signature(tmp.stat())
            replace_file(tmp, dest)
            durable = not versioned or cold_state.sync_after_commit(d)
    finally:
        tmp.unlink(missing_ok=True)

    # Invalidate cache for this job_id so next read picks up the new file stat
    with _pprof.phase("cache_invalidation"):
        with _STATE_CACHE_LOCK:
            _invalidate_cache(job_id)
            _SNAPSHOT_REVISIONS[str(dest.absolute())] = (
                written_signature, int(state.get("snapshot_revision") or 0), ref, versioned)
            if len(_SNAPSHOT_REVISIONS) > _STATE_CACHE_MAX_ENTRIES:
                _SNAPSHOT_REVISIONS.popitem(last=False)

    if durable and ref != previous_ref:
        cold_state.recycle(d, ref, previous_ref)

    # Derived read-model: save summary.json during this write path
    try:
        save_job_summary(job_id, state, output_dir=output_dir)
    except Exception:
        pass
    written_state_signature = (
        str(job_id), written_signature[2], written_signature[3], 0, 0)
    return durable, written_state_signature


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
    from folith.page_scope import page_scope_for_state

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
        "page_scope": page_scope_for_state(state),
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
        encoded = json_codec.dumps(summary)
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
    try:
        p = get_job_summary_path(job_id, output_dir=output_dir)
    except InvalidJobIdError:
        return None
    if not p.is_file():
        return None
    try:
        return json_codec.loads(p.read_bytes(), utf8_only=True)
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
                data = json_codec.loads(summary_path.read_bytes(), utf8_only=True)
                summaries.append(data)
                profiler.count("summary_cache_hit")
                continue
            except Exception:
                pass

        # Fallback to state.json if summary.json missing (DO NOT WRITE TO DISK)
        state_path = d / "state.json"
        if state_path.is_file():
            try:
                state = load_job_state_view(job_id, output_dir=out, include_layout=False)
            except cold_state.ColdStateError:
                state = None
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
            try:
                state = load_job_state_view(job_id, output_dir=output_dir, include_layout=False)
            except cold_state.ColdStateError:
                state = None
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
