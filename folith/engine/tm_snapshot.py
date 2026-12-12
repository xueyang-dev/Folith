"""Reusable project-TM snapshot + candidate index for the workbench (#819).

The workbench asks for TM candidates every time the selected segment changes.
The old path called ``core.load_tm(project)`` (read + decode + clean the whole
TM file) and built a fresh ``TmCandidateIndex`` for **every** request, so
switching between segments in a large project repeated an O(n) disk read and an
O(n) index build each time.

This module keeps one immutable ``(tm signature -> index)`` entry per
``(project, target language)``.  The signature is the TM file's
``mtime_ns + size + inode``; a re-save (TMX import, delete, review withdrawal,
external update) changes it, so the first query after the change rebuilds.  The
index is a read-only snapshot — the same contract ``tm_candidate_index`` already
documents — and candidate assembly is still delegated to ``tm_store.tm_candidates``
with the identical arguments, so order, scores, truncation/empty state, and
context-conflict flags do not change.

Thread safety: lookups/builds are serialized on one lock; the returned index is
never mutated, so concurrent queries can share it.  The cache is owned by the
workbench view (not a process global) and is bounded, so a task switch cannot
retain an unbounded number of 50k-entry indexes.
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

from folith.engine import tm_store
from folith.textual import normalize_language


class _Entry:
    __slots__ = ("signature", "index")

    def __init__(self, signature: Tuple[int, int, int] | None, index: Any) -> None:
        self.signature = signature
        self.index = index


class TmSnapshotCache:
    """Bounded, revision-aware TM snapshots for candidate queries."""

    def __init__(self, max_entries: int = 4) -> None:
        self._max_entries = max(1, int(max_entries or 1))
        self._lock = threading.RLock()
        self._entries: "OrderedDict[Tuple[str, str], _Entry]" = OrderedDict()
        self._stats = {"loads": 0, "index_builds": 0, "hits": 0, "misses": 0}

    # -- introspection -----------------------------------------------------
    def stats(self) -> Dict[str, int]:
        with self._lock:
            return dict(self._stats)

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

    # -- query -------------------------------------------------------------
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
        path = str(tm_store.tm_path(project_id))
        key = (path, language)
        with self._lock:
            entry = self._entries.get(key)
            signature = _signature(path)
            if entry is not None and entry.signature == signature:
                self._stats["hits"] += 1
                self._entries.move_to_end(key)
                index = entry.index
            else:
                self._stats["misses"] += 1
                index = self._build(project_id, target_lang, path)
                before = signature
                after = _signature(path)
                if before != after:
                    # The file changed while it was being read: a second read
                    # avoids caching a pre-update snapshot under the new
                    # signature (the next query would then be wrong, not slow).
                    index = self._build(project_id, target_lang, path)
                    signature = _signature(path)
                else:
                    signature = after
                self._entries[key] = _Entry(signature, index)
                self._entries.move_to_end(key)
                while len(self._entries) > self._max_entries:
                    self._entries.popitem(last=False)
        # The index is immutable, so assembling the response outside the lock
        # cannot race with another thread replacing the cache entry.
        return tm_store.tm_candidates(
            {}, source, target_lang, previous_source=previous_source,
            next_source=next_source, limit=limit, index=index)

    def _build(self, project_id, target_lang, path: str):
        # Imported lazily: this module lives under ``folith.engine`` and the
        # translation memory loader is still owned by ``core``.
        import core

        tm = core.load_tm(project_id)
        index = tm_store.tm_candidate_index(tm, target_lang)
        self._stats["loads"] += 1
        self._stats["index_builds"] += 1
        return index


def _signature(path: str) -> Optional[Tuple[int, int, int]]:
    """Stable cache key for one TM file; ``None`` when it does not exist."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (int(stat.st_mtime_ns), int(stat.st_size), int(getattr(stat, "st_ino", 0)))
