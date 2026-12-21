"""Idle background reconciliation of segment rows after a projection (#1009).

A saved edit returns a new authoritative state.  Applying it synchronously to
every row of a 10,000-segment book would stall the GUI thread; only the current
segment and the rows visible in the viewport are updated inline, and the rest
are folded in from a single shared ``QTimer`` in slices no longer than 16 ms.

Rules:
* every changed row is updated once (no duplicate/no dropped row);
* a newer projection cancels the previous batch, and stale batches never
  overwrite newer state;
* the segment being edited and pending-save overlays are never overwritten.
"""
from __future__ import annotations

import dataclasses
import time

from PySide6.QtCore import QTimer

from . import adapter


class ProjectionRowSync:
    #: Per-tick wall-clock budget for background row reconciliation.
    CHUNK_SECONDS = 0.016
    #: Hard row cap per tick keeps the following model notification small too.
    MAX_ROWS_PER_TICK = 1024

    def __init__(self, view) -> None:
        self.view = view
        self._timer = QTimer(view)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._tick)
        self._generation = 0
        self._state: dict | None = None
        self._pending: list[int] = []
        self._pending_set: set[int] = set()
        self._cursor = 0
        self._processed = 0
        self._cancelled = 0
        self._ticks = 0
        self._last_tick_seconds = 0.0

    def cancel(self) -> None:
        self._generation += 1
        self._cancelled += 1
        self._timer.stop()
        self._state = None
        self._pending = []
        self._pending_set.clear()
        self._cursor = 0

    @property
    def active(self) -> bool:
        return bool(self._pending_set or self._timer.isActive())

    @property
    def pending_count(self) -> int:
        return len(self._pending_set)

    def flush_index(self, index: int) -> bool:
        """Bring one requested row up to the latest state immediately."""
        if self._state is None or index not in self._pending_set:
            return False
        self._pending_set.discard(index)
        self._apply_indices([index])
        return True

    def schedule(self, state: dict, *, immediate: list[int] | None = None) -> None:
        """Start one generation for ``state`` and update urgent rows now."""
        self.cancel()
        view = self.view
        pairs = state.get("pairs") if isinstance(state, dict) else None
        if (not isinstance(pairs, list) or not pairs
                or len(pairs) != len(view._all_rows)
                or view._filters_active()):
            return
        self._state = state
        self._generation += 1
        generation = self._generation
        urgent = {index for index in (immediate or ()) if 0 <= index < len(pairs)}
        current = view._current_index
        if 0 <= current < len(pairs):
            urgent.add(current)
        for position in view._visible_grid_rows():
            if 0 <= position < len(view._rows):
                urgent.add(view._rows[position].index)
        urgent.update(view._pending_saved)
        if urgent:
            self._apply_indices(sorted(urgent))
        remaining = [index for index in range(len(pairs)) if index not in urgent]
        if remaining and generation == self._generation:
            self._pending = remaining
            self._pending_set = set(remaining)
            self._cursor = 0
            self._timer.start(0)

    # -- internals ---------------------------------------------------------
    def _updated_row(self, existing, pair: dict, index: int):
        view = self.view
        if not isinstance(pair, dict):
            return existing
        if index == view._current_index and view.has_uncommitted_editor_change():
            # The user owns this row right now; never replace it under the
            # cursor with a background snapshot.
            return existing
        target = str(pair.get("target") or "")
        source = (str(pair.get("source") or "")
                  if "source" in pair else str(existing.source or ""))
        uid = str(pair.get("segment_uid") or "") or str(existing.segment_uid or index)
        status = adapter._pair_status(pair)
        reviewed = bool(pair.get("reviewed"))
        human_edited = bool(pair.get("human_edited"))
        excluded = bool(pair.get("excluded"))
        readonly = bool(pair.get("readonly"))
        stale = bool(existing.stale_draft
                     or (existing.has_draft and existing.target != target))
        pending = index in view._pending_saved
        if (not pending and existing.segment_uid == uid
                and existing.source == source and existing.target == target
                and existing.status == status and existing.reviewed == reviewed
                and existing.human_edited == human_edited
                and existing.excluded == excluded
                and existing.readonly == readonly
                and existing.stale_draft == stale):
            return existing
        updated = dataclasses.replace(
            existing, segment_uid=uid, source=source, target=target,
            status=status, reviewed=reviewed, human_edited=human_edited,
            excluded=excluded, readonly=readonly, stale_draft=stale,
        )
        if pending:
            updated = view._with_pending_save(updated)
        if updated == existing:
            return existing
        return updated

    def _apply_indices(self, indices: list[int]) -> None:
        view = self.view
        state = self._state
        if state is None:
            return
        pairs = state.get("pairs") or []
        changed_positions: list[int] = []
        changed_indexes: list[int] = []
        for index in indices:
            if not (0 <= index < len(pairs) and index < len(view._all_rows)):
                continue
            existing = view._all_rows[index]
            if existing is None or existing.index != index:
                continue
            updated = self._updated_row(existing, pairs[index], index)
            if updated is existing:
                continue
            old_uid = existing.segment_uid
            view._all_rows[index] = updated
            if old_uid and old_uid != updated.segment_uid:
                view._rows_by_uid.pop(old_uid, None)
            view._rows_by_index[index] = updated
            view._rows_by_uid[updated.segment_uid] = updated
            position = view._pos_by_index.get(index)
            if (position is not None and 0 <= position < len(view._rows)
                    and view._rows[position].index == index):
                view._rows[position] = updated
                changed_positions.append(position)
            changed_indexes.append(index)
        if changed_positions:
            view._segment_model.update_rows(view._rows, changed_positions)
            view._schedule_row_heights(positions=changed_positions)
            selected = set(view.selected_indexes())
            if selected & set(changed_indexes):
                view._sync_selection_count()
        self._processed += len(indices)

    def _tick(self) -> None:
        if self._state is None:
            return
        generation = self._generation
        self._ticks += 1
        tick_started = time.perf_counter()
        deadline = tick_started + self.CHUNK_SECONDS
        view = self.view
        state = self._state
        pairs = state.get("pairs") or []
        changed_positions: list[int] = []
        changed_indexes: list[int] = []
        pending = self._pending
        cursor = self._cursor
        picked = 0
        while (cursor < len(pending) and picked < self.MAX_ROWS_PER_TICK
               and time.perf_counter() < deadline):
            index = pending[cursor]
            cursor += 1
            picked += 1
            if index not in self._pending_set:
                continue
            self._pending_set.discard(index)
            if not (0 <= index < len(pairs) and index < len(view._all_rows)):
                continue
            existing = view._all_rows[index]
            if existing is None or existing.index != index:
                continue
            updated = self._updated_row(existing, pairs[index], index)
            if updated is existing:
                continue
            old_uid = existing.segment_uid
            view._all_rows[index] = updated
            if old_uid and old_uid != updated.segment_uid:
                view._rows_by_uid.pop(old_uid, None)
            view._rows_by_index[index] = updated
            view._rows_by_uid[updated.segment_uid] = updated
            position = view._pos_by_index.get(index)
            if (position is not None and 0 <= position < len(view._rows)
                    and view._rows[position].index == index):
                view._rows[position] = updated
                changed_positions.append(position)
            changed_indexes.append(index)
        self._cursor = cursor
        if changed_positions:
            view._segment_model.update_rows(view._rows, changed_positions)
            view._schedule_row_heights(positions=changed_positions)
            selected = set(view.selected_indexes())
            if selected & set(changed_indexes):
                view._sync_selection_count()
        self._processed += picked
        self._last_tick_seconds = time.perf_counter() - tick_started
        if (generation == self._generation and self._pending_set
                and cursor < len(pending)):
            self._timer.start(0)
        elif generation == self._generation:
            self._state = None
            self._pending = []
            self._pending_set.clear()
            self._cursor = 0
