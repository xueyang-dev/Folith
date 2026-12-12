"""Ordered background saving for workbench segment notes (#820).

The GUI slot used to read and rewrite the whole notes file and then rebuild the
whole segment table.  This controller keeps one serial queue per running view:
a newer note for the same ``(job, uid)`` replaces an older queued one, writes
never overtake each other, and the GUI callback updates one row after the write
lands.  A failed write leaves the editor text untouched so the save button can
retry it.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QObject

from . import i18n
from .note_store import write_note
from .workers import TaskRunner

_SAVE_FAILED = "批注保存失败：{v0}"


@dataclass
class _Pending:
    job_id: str
    segment_uid: str
    text: str


class NoteSaveController(QObject):
    def __init__(self, view) -> None:
        super().__init__(view)
        self.view = view
        self.runner = TaskRunner(self, max_threads=1)
        self._queue: list[_Pending] = []
        self._current: _Pending | None = None

    @property
    def busy(self) -> bool:
        return self._current is not None or bool(self._queue)

    def save(self, job_id: str, segment_uid: str, text: str) -> None:
        if not job_id or not segment_uid:
            return
        # Coalesce only queued work: the running write cannot be cancelled, but
        # the newest value for that row still wins once it is re-queued.
        for pending in self._queue:
            if pending.job_id == job_id and pending.segment_uid == segment_uid:
                pending.text = text
                return
        self._queue.append(_Pending(job_id, segment_uid, text))
        self._start_next()

    def _start_next(self) -> None:
        if self._current is not None or not self._queue:
            return
        pending = self._queue.pop(0)
        self._current = pending
        self.runner.submit(
            lambda: write_note(pending.job_id, pending.segment_uid, pending.text),
            on_done=lambda note: self._finish(pending, note, ""),
            on_error=lambda message, _detail: self._finish(pending, None, message),
            label="save_note")

    def _finish(self, pending: _Pending, note, error: str) -> None:
        self._current = None
        self._apply_result(pending, note, error)
        self._start_next()

    def _apply_result(self, pending: _Pending, note, error: str) -> None:
        view = self.view
        if pending.job_id != view.job_id:
            return
        if error:
            if pending.segment_uid == view._loaded_uid:
                view.segment_status.set_status(
                    i18n.tr(_SAVE_FAILED, v0=error), "error")
            return
        old_present = pending.segment_uid in view._notes
        if note is None:
            view._notes.pop(pending.segment_uid, None)
        else:
            view._notes[pending.segment_uid] = dict(note)
        new_present = pending.segment_uid in view._notes
        model = getattr(view, "_segment_model", None)
        if model is not None:
            model.update_note(pending.segment_uid, note)
        if pending.segment_uid == view._loaded_uid:
            view.note_box.apply_saved(note)
        # The notes filter is a whole-table visibility rule; only that rare
        # active-filter case repaints the visible set.  With the filter off a
        # one-row model notification is the entire update.
        if (old_present != new_present
                and view.filter_actions["notes"].isChecked()):
            view._render_segments()
