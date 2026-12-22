"""Background activity-log reads for the workbench (#1009 OC-351).

``_render_activity`` used to call ``adapter.activity_events`` synchronously when
no worker projection was ready, which blocked the GUI thread inside the save
callback (``ui.notice`` -> ``set_task_notice`` -> ``_render_activity``).  The
read now runs on its own single-thread worker; only the panel paint stays on
the GUI thread.  A newer log revision, a newer save or a task switch invalidates
the in-flight result so stale rows can never overwrite newer ones.
"""
from __future__ import annotations

from . import adapter, render_guard
from .workers import TaskRunner


class _ActivityLoader:
    def __init__(self, view) -> None:
        self.view = view
        self._runner = TaskRunner(view, max_threads=1)
        self._generation = 0
        self._in_flight: str | None = None
        self._pending = None
        self._job_id = ""

    @property
    def busy(self) -> bool:
        return self._in_flight is not None or self._pending is not None

    def request(self) -> None:
        view = self.view
        job_id = view.job_id
        if not job_id:
            return
        if job_id != self._job_id:
            self._job_id = job_id
            self._generation += 1
            self._pending = None
            view.activity_panel.set_rows([], signature="")
            render_guard.clear(view.activity_panel, "activity")
        revision = adapter.activity_signature(job_id)
        signature = f"{job_id}|{revision}"
        if signature == view.activity_panel.signature():
            return
        models = getattr(view, "_models", None) or {}
        rows = (models.get("activity")
                if models.get("activity_signature") == revision else None)
        if rows is not None:
            # A ready worker projection beats any older read still in flight.
            self._generation += 1
            self._pending = None
            self._paint(job_id, signature, rows)
            return
        if signature == self._in_flight:
            self._pending = None
            return
        if self._pending is not None and self._pending[2] == signature:
            return
        self._pending = (job_id, revision, signature, dict(view._state or {}))
        self._start_next()

    def _paint(self, job_id: str, signature: str, rows) -> None:
        view = self.view
        if job_id != view.job_id:
            return
        panel = view.activity_panel
        render_guard.clear(panel, "activity")
        if panel.signature() != signature:
            panel.set_rows((rows or [])[-50:], signature=signature)

    def _start_next(self) -> None:
        if self._in_flight is not None or self._pending is None:
            return
        job_id, revision, signature, state = self._pending
        self._pending = None
        self._in_flight = signature
        generation = self._generation
        panel = self.view.activity_panel

        def read():
            try:
                return (adapter.activity_events(job_id, state=state), None)
            except render_guard.RENDER_FAILURES as exc:
                return (None, exc)

        def done(result) -> None:
            rows, error = result
            if self._in_flight == signature:
                self._in_flight = None
            view = self.view
            if generation != self._generation:
                self._start_next()
                return
            if job_id != view.job_id:
                self._start_next()
                return
            try:
                current = adapter.activity_signature(job_id)
            except Exception:  # noqa: BLE001 - a failed stat keeps the result usable
                current = revision
            if current != revision:
                self.request()
                self._start_next()
                return
            if error is not None:
                render_guard.record(panel, "activity", error)
                panel.set_rows([], signature="")
            else:
                self._paint(job_id, signature, rows)
            self._start_next()

        def failed(_message: str, _detail: str) -> None:
            if self._in_flight == signature:
                self._in_flight = None
            self._start_next()

        self._runner.submit(read, on_done=done, on_error=failed,
                            label="activity-events")


def render_activity(view) -> None:
    """Paint ready activity rows or schedule one background read."""
    loader = getattr(view, "_activity_loader", None)
    if loader is None:
        loader = _ActivityLoader(view)
        view._activity_loader = loader
    loader.request()
