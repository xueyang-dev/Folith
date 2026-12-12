"""Ordered background saving for workbench segment notes (#820).

The GUI slot used to read and rewrite the whole notes file and then rebuild the
whole segment table.  This controller keeps one serial queue per running view:
a newer note for the same ``(job, uid)`` replaces an older queued one, writes
never overtake each other, and the GUI callback updates one row after the write
lands.  A failed write leaves the editor text untouched so the save button can
retry it.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication, QObject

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
        self._failures = 0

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

    def flush(self, timeout_ms: int = 3000) -> bool:
        """Drain the queue on the GUI thread, bounded by ``timeout_ms``.

        The event loop must keep turning while a write runs: the next queued
        item is only submitted from the completion callback.  Returning False
        means the caller must not claim the notes were saved.
        """
        failures_before = self._failures
        deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
        app = QCoreApplication.instance()
        while self.busy and time.monotonic() < deadline:
            if self._current is None:
                self._start_next()
            if app is not None:
                app.processEvents()
            if self._current is not None:
                self.runner.wait_for_done(20)
            if app is not None:
                app.processEvents()
            time.sleep(0.005)
        return not self.busy and self._failures == failures_before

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
        if error:
            self._failures += 1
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


def drain_before_exit(window, timeout_ms: int = 3000, *, forced: bool = False) -> bool:
    """Flush the workbench note queue before the window is allowed to close.

    ``False`` means an interactive close must stay open: the caller shows the
    critical message this function sets, instead of silently exiting while a
    note is still queued.  A forced close only reports the risk.
    """
    view = getattr(window, "workbench", None)
    if view is None or not hasattr(view, "_note_saver"):
        return True
    if view._note_saver.flush(timeout_ms):
        return True
    window._log("exit: note saves still pending")
    if forced:
        window._notice(i18n.tr("批注仍在保存；强制退出后未完成的批注可能丢失。"),
                       task=False)
        return True
    window._exit_in_progress = False
    window._pending_update = False
    window._critical(
        i18n.tr("批注尚未保存"),
        i18n.tr("批注仍在后台保存，已等待 {v0} 秒。请稍后重试退出；"
                "未完成的批注可能尚未落盘。", v0=timeout_ms // 1000))
    return False
