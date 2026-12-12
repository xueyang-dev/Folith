"""Reusable project-TM snapshot + candidate index for the workbench (#819).

The workbench asks for TM candidates every time the selected segment changes.
The old path called ``core.load_tm(project)`` (read + decode + clean the whole
TM file) and built a fresh ``TmCandidateIndex`` for **every** request, so
switching between segments in a large project repeated an O(n) disk read and an
O(n) index build each time.

This module keeps a **process-level** snapshot cache keyed by
``(TM path, normalized target language, file signature)``.  The signature is
``mtime_ns + size + inode``; a re-save (TMX import, delete, review withdrawal,
external update) changes it, so the first query after the change rebuilds.
The index is a read-only snapshot — the same contract ``tm_candidate_index``
already documents — and candidate assembly is still delegated to
``tm_store.tm_candidates`` with identical arguments, so order, scores,
truncation/empty state, and context-conflict flags do not change.

Memory policy
-------------
The default cache keeps **one** index (the current project's) and refuses to
cache an index whose conservative estimate exceeds :data:`DEFAULT_MAX_INDEX_BYTES`
(64 MiB).  An oversized or continuously-changing file is still queried through
the direct path, just not retained.  ``estimate_index_bytes`` is a deterministic
estimate (per-entry object overhead + UTF-8 text bytes), not tracemalloc; the
50k prose fixture measures ~60.9 MB, below the default cap.

Race policy
-----------
Every build is bracketed by a signature read before and after the load+build.
If they differ, the snapshot is rebuilt (bounded attempts, default 3); the
cache entry is keyed by the **pre-read** signature only when it remained stable,
so a late external write cannot be cached under a newer signature.  After the
attempt limit the query uses the freshly built index directly and does not
cache it.
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

from folith.engine import tm_store
from folith.textual import normalize_language

#: Default cache keeps the current project only (B3 ruling).
DEFAULT_MAX_ENTRIES = 1
#: Per-snapshot budget measured in bytes actually retained by the index build.
#: Over this the query stays on the direct path (no cache); see ``_measure_build``.
DEFAULT_MAX_INDEX_BYTES = 64 * 1024 * 1024
#: A file that changes during every read is retried this many times, then not cached.
MAX_BUILD_ATTEMPTS = 3
#: Per-entry object/dict/list overhead used by :func:`estimate_index_bytes`.
_ENTRY_OVERHEAD_BYTES = 384
_TEXT_OVERHEAD_FACTOR = 1.15


class _Entry:
    __slots__ = ("index", "estimated_bytes")

    def __init__(self, index: Any, estimated_bytes: int) -> None:
        self.index = index
        self.estimated_bytes = estimated_bytes


class TmSnapshotCache:
    """Bounded, revision-aware TM snapshots for candidate queries."""

    def __init__(self, max_entries: int = DEFAULT_MAX_ENTRIES,
                 max_bytes: int = DEFAULT_MAX_INDEX_BYTES,
                 max_attempts: int = MAX_BUILD_ATTEMPTS) -> None:
        self._max_entries = max(1, int(max_entries or 1))
        self._max_bytes = max(0, int(max_bytes))
        self._max_attempts = max(1, int(max_attempts))
        self._lock = threading.RLock()
        self._entries: "OrderedDict[Tuple[str, str, object], _Entry]" = OrderedDict()
        self._stats = {
            "loads": 0, "index_builds": 0, "hits": 0, "misses": 0,
            "oversize": 0, "unstable": 0, "entries": 0, "bytes": 0,
        }

    # -- introspection -----------------------------------------------------
    def stats(self) -> Dict[str, int]:
        with self._lock:
            data = dict(self._stats)
            data["entries"] = len(self._entries)
            data["bytes"] = sum(entry.estimated_bytes
                                for entry in self._entries.values())
            return data

    def reset_stats(self) -> None:
        with self._lock:
            for key in self._stats:
                self._stats[key] = 0

    def invalidate(self, project_id: Optional[str] = None) -> None:
        """Drop one project (all languages) or every cached snapshot."""
        with self._lock:
            if project_id is None:
                self._entries.clear()
                return
            path = str(tm_store.tm_path(project_id))
            for key in [key for key in self._entries if key[0] == path]:
                self._entries.pop(key, None)

    # -- public query ------------------------------------------------------
    def snapshot(self, project_id, target_lang):
        """Return the current read-only candidate index (public for #921 prompt path)."""
        language = normalize_language(target_lang)
        if not language:
            return tm_store.tm_candidate_index({}, target_lang)
        index, status = self._resolve(project_id, target_lang, language)
        if status == "unstable" or index is None:
            # Never cache an unstable snapshot; build once for this caller.
            index, _ = self._measure_build(project_id, target_lang)
        return index

    def candidates(self, project_id, target_lang, source, *, previous_source=None,
                   next_source=None, limit: Optional[int] = 5):
        """Same result as ``tm_candidates(load_tm(project), ...)``, reusing the index."""
        language = normalize_language(target_lang)
        if not language or not str(source or "").strip():
            # tm_candidates already fails closed with a labelled empty result;
            # do not build an index for a query that cannot use one.
            return tm_store.tm_candidates(
                {}, source, target_lang, previous_source=previous_source,
                next_source=next_source, limit=limit)
        index, status = self._resolve(project_id, target_lang, language)
        if status == "unstable" or index is None:
            # A file changing during every build is never cached; answer this
            # request through the old direct path instead of returning the
            # last (possibly stale) build.
            return self._direct_candidates(
                project_id, target_lang, source,
                previous_source=previous_source, next_source=next_source,
                limit=limit)
        # The index is immutable, so assembling the response outside the lock
        # cannot race with another thread replacing the cache entry.
        return tm_store.tm_candidates(
            {}, source, target_lang, previous_source=previous_source,
            next_source=next_source, limit=limit, index=index)

    # -- internal ----------------------------------------------------------
    def _resolve(self, project_id, target_lang, language: str):
        path = str(tm_store.tm_path(project_id))
        with self._lock:
            # Read the signature *inside* the lock: a write between a pre-lock
            # stat and the lookup used to return the old entry (R3-23 B1a).
            current = _signature(path)
            key = (path, language, current)
            entry = self._entries.get(key)
            if entry is not None:
                # Confirm the file did not change while we looked up the entry;
                # otherwise fall through and rebuild from the newer signature.
                confirmed = _signature(path)
                if confirmed == current:
                    self._stats["hits"] += 1
                    self._entries.move_to_end(key)
                    return entry.index, "hit"
                current = confirmed
            self._stats["misses"] += 1
            index = None
            stable = False
            stable_signature = None
            measured_bytes = 0
            for _attempt in range(self._max_attempts):
                before = _signature(path)
                index, measured_bytes = self._measure_build(project_id, target_lang)
                after = _signature(path)
                if before == after:
                    stable = True
                    stable_signature = before
                    break
            if not stable or index is None:
                # A file changing on every read is not worth caching and the
                # last build may be stale; the caller must use the direct path.
                self._stats["unstable"] += 1
                return None, "unstable"
            if measured_bytes > self._max_bytes:
                self._stats["oversize"] += 1
                return index, "oversize"
            # Key by the stable pre-read signature; a late write after this
            # point produces a different key on the next query and rebuilds.
            stable_key = (path, language, stable_signature)
            self._entries[stable_key] = _Entry(index, measured_bytes)
            self._entries.move_to_end(stable_key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
            return index, "cached"

    def _measure_build(self, project_id, target_lang):
        """Load the TM, build one index, and return ``(index, retained bytes)``.

        ``tracemalloc`` starts **after** ``load_tm`` so the measurement covers
        the index the cache retains, not the whole decoded TM (the reviewer's
        50k reference measures the index the same way).  If tracing is already
        on, do not stop it; fall back to the conservative estimator when the
        counter is unavailable/zero.
        """
        import core
        import tracemalloc

        tm = core.load_tm(project_id)
        with self._lock:
            self._stats["loads"] += 1
        started = not tracemalloc.is_tracing()
        if started:
            tracemalloc.start()
        before = tracemalloc.get_traced_memory()[0]
        try:
            index = self._build(project_id, target_lang, tm=tm)
        finally:
            after = tracemalloc.get_traced_memory()[0]
            if started:
                tracemalloc.stop()
        measured = max(0, int(after) - int(before))
        return index, measured if measured else estimate_index_bytes(index)

    def _build(self, project_id, target_lang, *, tm=None):
        # Imported lazily: this module lives under ``folith.engine`` and the
        # translation memory loader is still owned by ``core``.
        if tm is None:
            import core

            tm = core.load_tm(project_id)
            with self._lock:
                self._stats["loads"] += 1
        index = tm_store.tm_candidate_index(tm, target_lang)
        with self._lock:
            self._stats["index_builds"] += 1
        return index

    def _direct_candidates(self, project_id, target_lang, source, *,
                           previous_source=None, next_source=None,
                           limit: Optional[int] = 5):
        """The old direct path, used when no stable snapshot can be cached."""
        import core

        tm = core.load_tm(project_id)
        index = tm_store.tm_candidate_index(tm, target_lang)
        with self._lock:
            self._stats["loads"] += 1
            self._stats["index_builds"] += 1
        return tm_store.tm_candidates(
            tm, source, target_lang, previous_source=previous_source,
            next_source=next_source, limit=limit, index=index)


def estimate_index_bytes(index: Any) -> int:
    """Conservative deterministic estimate of an index snapshot's memory.

    Per entry: one record dict + the list/dict slots and small ints (~384 B).
    Text: the scope keys, sources, normalized strings and targets as UTF-8
    bytes, times 1.15 for the string object overhead.  This is deliberately
    conservative and cheap; it is a budget gate, not an allocator measurement.
    The 50k prose fixture estimates ~60.9 MB.
    """
    entries = len(index)
    if not entries:
        return 0
    text_bytes = 0
    for key, source, normalized, record in zip(
            index.keys, index.sources, index.normalized, index.records):
        text_bytes += len(str(key).encode("utf-8"))
        text_bytes += len(str(source).encode("utf-8"))
        text_bytes += len(str(normalized).encode("utf-8"))
        text_bytes += len(str((record or {}).get("target") or "").encode("utf-8"))
    return int(entries * _ENTRY_OVERHEAD_BYTES + text_bytes * _TEXT_OVERHEAD_FACTOR)


def _signature(path: str) -> Optional[Tuple[int, int, int]]:
    """Stable cache key for one TM file; ``None`` when it does not exist."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (int(stat.st_mtime_ns), int(stat.st_size), int(getattr(stat, "st_ino", 0)))


#: Process-level shared cache: every workbench in this process sees the same
#: one current-project snapshot (B3).  ``None`` until first use.
_SHARED: Optional[TmSnapshotCache] = None
_SHARED_LOCK = threading.Lock()


def shared_cache() -> TmSnapshotCache:
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = TmSnapshotCache()
        return _SHARED


def reset_shared_cache() -> None:
    """Test/lifecycle hook: forget the process-level snapshot (not used in product)."""
    global _SHARED
    with _SHARED_LOCK:
        _SHARED = None


def snapshot_for(project_id, target_lang):
    """Public snapshot getter; #921's prompt path should use this after merge."""
    return shared_cache().snapshot(project_id, target_lang)
