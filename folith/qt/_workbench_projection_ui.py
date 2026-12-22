"""Deferred application of whole-document projection renders (#1009 OC-312).

``WorkbenchView.apply_projection`` updates the authoritative state, the current
segment and the visible grid rows immediately.  The remaining panel renders are
scheduled here in small slices so one save never blocks the GUI thread for a
long turn.  A newer projection cancels the previous queue; stale tasks cannot
paint over newer state.
"""
from __future__ import annotations

import time
from collections import deque

from PySide6.QtCore import QTimer
from shiboken6 import isValid


class ProjectionDeferred:
    #: Wall-clock budget for one idle slice; the ticket cap is 16 ms.
    CHUNK_SECONDS = 0.012

    def __init__(self, view) -> None:
        self.view = view
        self._timer = QTimer(view)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._tick)
        view.destroyed.connect(self._on_view_destroyed)
        self._tasks: deque = deque()
        self._generation = 0
        self._on_idle = None

    @property
    def active(self) -> bool:
        timer_alive = self._timer is not None and isValid(self._timer)
        return bool(self._tasks) or (timer_alive and self._timer.isActive())

    def cancel(self) -> None:
        self._generation += 1
        if self._timer is not None and isValid(self._timer):
            self._timer.stop()
        self._tasks.clear()
        callback, self._on_idle = self._on_idle, None
        if callback is not None:
            callback()

    def _on_view_destroyed(self, *_args) -> None:
        """Release any deferred callback when the view disappears first."""
        self._generation += 1
        self._tasks.clear()
        self._timer = None
        callback, self._on_idle = self._on_idle, None
        if callback is not None:
            callback()

    def set_on_idle(self, callback) -> None:
        self._on_idle = callback
        if not self.active and callback is not None:
            self._on_idle = None
            callback()

    def schedule(self, tasks, *, on_idle=None) -> None:
        self.cancel()
        self._tasks = deque(task for task in tasks if callable(task))
        self._on_idle = on_idle
        if self._tasks and self._timer is not None:
            self._generation += 1
            self._timer.start(0)
        elif on_idle is not None:
            on_idle()

    def _tick(self) -> None:
        if not self._tasks:
            return
        generation = self._generation
        started = time.perf_counter()
        while self._tasks and time.perf_counter() - started < self.CHUNK_SECONDS:
            task = self._tasks.popleft()
            task()
            if generation != self._generation:
                return
        if self._tasks and generation == self._generation:
            self._timer.start(0)
            return
        if generation == self._generation:
            callback, self._on_idle = self._on_idle, None
            if callback is not None:
                callback()


def projection_tasks(view, *, refresh_delivery: bool = False) -> list:
    """Ordered idle tasks for ``WorkbenchView.apply_projection``."""
    from . import open_deferral
    from ._workbench_review_render import review_facts_live

    tasks = [
        lambda: open_deferral.render_or_defer_delivery(
            view, force=refresh_delivery),
    ]
    if view.review_panel._is_page_active():
        tasks.append(view._render_review)
    elif review_facts_live(view):
        tasks.append(lambda: view._render_review(allow_hidden=True))
    tasks.extend([
        view._render_terms,
        view._render_followup,
        view._sync_academic_tabs,
        view._render_report,
        view._render_cases,
        view._render_qa,
        view._render_activity,
        view._render_details,
        view._render_stage,
    ])
    return tasks
