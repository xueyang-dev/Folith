"""OC-340: slow-projection deferred UI must always release the in-flight flag.

OC-339 kept ``_state_load_in_flight`` true until ``ProjectionDeferred`` finished
the deferred panel renders.  That closes the idle-delivery-preview race, but
every way the deferred queue can end — completion, cancellation by a newer
projection, task switch, stale token, worker failure, apply failure, window
close or ``deleteLater`` — must release the flag so later polls can run.
"""
from __future__ import annotations

import threading
import time

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QApplication

from folith.qt.selftest import open_job_and_wait
from qt_client_window_test import client, qt_app  # noqa: F401


def _seed(client, name: str) -> str:
    import uuid

    adapter = client["adapter"]
    core = client["core"]
    job_id = f"{name}-{uuid.uuid4().hex[:8]}"
    state = core.new_job_state(f"{name}.docx")
    state["pairs"] = [{"source": f"Source {index}", "target": ""}
                      for index in range(3)]
    state["paras"] = [f"Source {index}" for index in range(3)]
    core.save_job_state(job_id, state)
    return job_id


def _open(window, job_id: str) -> None:
    window.timer.stop()
    open_job_and_wait(window, job_id)
    window.timer.stop()


def _pump(app, seconds: float, predicate) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _pending_slow_projection(window, job_id: str, timeout: float = 10.0) -> None:
    """Run a slow projection up to the point where its deferred UI is queued.

    ``sendPostedEvents`` delivers the worker's posted done callback without
    firing the newly started zero timer, which is exactly the Linux turn
    boundary OC-339 fixed.
    """
    assert not window._delta_projection_in_flight
    window._maybe_slow_projection(job_id, ("delivery",))
    assert window._delta_projection_in_flight
    deadline = time.monotonic() + timeout
    while window._delta_projection_in_flight and time.monotonic() < deadline:
        QCoreApplication.sendPostedEvents()
        time.sleep(0.01)
    assert not window._delta_projection_in_flight
    assert window._state_load_in_flight
    assert window.workbench._proj_ui.active


def _drain_projection(app, window, timeout: float = 10.0) -> None:
    assert _pump(app, timeout, lambda: (
        not window._state_load_in_flight
        and not window._delta_projection_in_flight
        and not window.workbench._proj_ui.active))


def _assert_poll_can_issue(client, window, monkeypatch) -> None:
    adapter = client["adapter"]
    original = adapter.delivery_preview
    calls: list[bool] = []

    def fresh(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(adapter, "delivery_preview", fresh)
    window._delivery_cache._at = 0.0
    window._delta_projection_at = 0.0
    window._poll_workbench()
    _drain_projection(client["app"], window)
    assert calls, "a settled window must be able to issue its next poll"


def _fresh_window(client):
    from folith.qt.window import MainWindow

    window = MainWindow(client["window"].config, client["window"].paths, None)
    window.show()
    client["app"].processEvents()
    return window


def _dispose_window(app, window) -> None:
    if window is None:
        return
    try:
        window.timer.stop()
        window._closing_accepted = True
        window.close()
        app.removeEventFilter(window)
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    except RuntimeError:
        pass


def test_projection_deferred_runs_on_idle_callback_once_on_cancel_and_schedule():
    from folith.qt._workbench_projection_ui import ProjectionDeferred

    view = QObject()
    deferred = ProjectionDeferred(view)
    calls: list[str] = []
    deferred.schedule([lambda: None], on_idle=lambda: calls.append("first"))
    deferred.schedule([lambda: None], on_idle=lambda: calls.append("second"))
    assert calls == ["first"], "replacing a pending queue must notify its owner"
    deferred.cancel()
    assert calls == ["first", "second"], "each registered callback fires once"
    deferred.set_on_idle(lambda: calls.append("third"))
    deferred.cancel()
    assert calls == ["first", "second", "third"]
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert calls == ["first", "second", "third"]


def test_projection_deferred_destroyed_view_releases_pending_on_idle():
    from folith.qt._workbench_projection_ui import ProjectionDeferred

    view = QObject()
    deferred = ProjectionDeferred(view)
    calls: list[bool] = []
    deferred.schedule([lambda: None], on_idle=lambda: calls.append(True))
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert calls == [True]


def test_new_projection_schedule_cancels_pending_slow_projection_and_releases(client, monkeypatch):
    window = client["window"]
    job_id = _seed(client, "replace-projection")
    _open(window, job_id)
    _pending_slow_projection(window, job_id)
    state = window._cached_state
    models = dict((window._cached_models or (None, {}))[1])
    runtime = models.get("runtime") or {}
    snapshots = models.get("snapshots") or []
    window.workbench.apply_projection(job_id, state, runtime, snapshots,
                                      models=models)
    assert not window._state_load_in_flight, (
        "a newer projection replacing the deferred queue must release the flag")
    assert window.workbench._proj_ui.active
    _drain_projection(client["app"], window)
    _assert_poll_can_issue(client, window, monkeypatch)


def test_switching_task_cancels_pending_projection_and_releases(client, monkeypatch):
    window = client["window"]
    first = _seed(client, "switch-from")
    second = _seed(client, "switch-to")
    _open(window, first)
    _pending_slow_projection(window, first)
    _open(window, second)
    assert window._current_job_id == second
    assert not window._state_load_in_flight
    assert not window.workbench._proj_ui.active
    _assert_poll_can_issue(client, window, monkeypatch)


def test_stale_projection_token_releases_in_flight_and_reissues_pending_poll(client, monkeypatch):
    window, adapter, app = (client["window"], client["adapter"], client["app"])
    job_id = _seed(client, "stale-token")
    _open(window, job_id)
    gui = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    real_load = adapter.load_workbench_state

    def blocked(job):
        if job == job_id and threading.get_ident() != gui:
            entered.set()
            assert release.wait(10)
        return real_load(job)

    monkeypatch.setattr(adapter, "load_workbench_state", blocked)
    polls: list[bool] = []
    real_poll = window._poll_workbench
    monkeypatch.setattr(window, "_poll_workbench",
                        lambda: (polls.append(True), real_poll())[1])
    window._pending_poll = True
    try:
        window._maybe_slow_projection(job_id, ("delivery",))
        assert _pump(app, 10, entered.is_set)
        window._save_projection_token += 1
        release.set()
        _drain_projection(app, window)
    finally:
        release.set()
        monkeypatch.setattr(adapter, "load_workbench_state", real_load)
        monkeypatch.setattr(window, "_poll_workbench", real_poll)
    assert not window._state_load_in_flight
    assert not window._delta_projection_in_flight
    assert window._pending_poll is False
    assert polls, "the pending poll must be re-issued after the stale token"


def test_failed_projection_releases_in_flight_and_reissues_pending_poll(client, monkeypatch):
    window, adapter, app = (client["window"], client["adapter"], client["app"])
    job_id = _seed(client, "failed-projection")
    _open(window, job_id)
    real_models = adapter.workbench_models
    failures: list[str] = []

    def fail_once(*args, **kwargs):
        if not failures:
            failures.append("boom")
            raise RuntimeError("projection read failed")
        return real_models(*args, **kwargs)

    monkeypatch.setattr(adapter, "workbench_models", fail_once)
    polls: list[bool] = []
    real_poll = window._poll_workbench
    monkeypatch.setattr(window, "_poll_workbench",
                        lambda: (polls.append(True), real_poll())[1])
    window._pending_poll = True
    window._maybe_slow_projection(job_id, ("delivery",))
    _drain_projection(app, window)
    assert failures
    assert not window._state_load_in_flight
    assert not window._delta_projection_in_flight
    assert window._pending_poll is False
    assert polls, "the pending poll must be re-issued after a failed projection"


def test_apply_projection_failure_releases_in_flight_and_reissues_pending_poll(
        client, monkeypatch):
    window, adapter, app = (client["window"], client["adapter"], client["app"])
    job_id = _seed(client, "apply-failure")
    _open(window, job_id)
    workbench = window.workbench
    real_apply = workbench.apply_projection
    failures: list[str] = []

    def fail_once(*args, **kwargs):
        if not failures:
            failures.append("boom")
            raise RuntimeError("apply projection failed")
        return real_apply(*args, **kwargs)

    monkeypatch.setattr(workbench, "apply_projection", fail_once)
    polls: list[bool] = []
    real_poll = window._poll_workbench
    monkeypatch.setattr(window, "_poll_workbench",
                        lambda: (polls.append(True), real_poll())[1])
    window._pending_poll = True
    window._maybe_slow_projection(job_id, ("delivery",))
    assert _pump(app, 10, lambda: bool(failures) and not window._delta_projection_in_flight)
    assert _pump(app, 10, lambda: not window._state_load_in_flight)
    assert failures
    assert not window._state_load_in_flight
    assert not window._delta_projection_in_flight
    assert window._pending_poll is False
    assert polls, "the pending poll must be re-issued after an apply failure"
    _drain_projection(app, window)


def test_closing_window_during_deferred_projection_releases_in_flight(client):
    app = client["app"]
    window = _fresh_window(client)
    try:
        job_id = _seed(client, "close-projection")
        _open(window, job_id)
        _pending_slow_projection(window, job_id)
        assert window._state_load_in_flight
        window._closing_accepted = True
        window.close()
        assert not window._state_load_in_flight
        assert not window.workbench._proj_ui.active
    finally:
        _dispose_window(app, window)


def test_closing_window_while_projection_worker_runs_releases_in_flight(
        client, monkeypatch):
    app = client["app"]
    adapter = client["adapter"]
    window = _fresh_window(client)
    job_id = _seed(client, "close-running-projection")
    _open(window, job_id)
    gui = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    real_load = adapter.load_workbench_state

    def blocked(job):
        if job == job_id and threading.get_ident() != gui:
            entered.set()
            assert release.wait(10)
        return real_load(job)

    monkeypatch.setattr(adapter, "load_workbench_state", blocked)
    try:
        window._maybe_slow_projection(job_id, ("delivery",))
        assert _pump(app, 10, entered.is_set)
        assert window._state_load_in_flight
        assert window._delta_projection_in_flight
        window._closing_accepted = True
        window.close()
        assert not window._state_load_in_flight
        assert not window._delta_projection_in_flight
    finally:
        release.set()
        monkeypatch.setattr(adapter, "load_workbench_state", real_load)
        _pump(app, 10, lambda: not window.runner.busy)
        _dispose_window(app, window)


def test_deleting_workbench_during_deferred_projection_releases_in_flight(client):
    app = client["app"]
    window = _fresh_window(client)
    job_id = _seed(client, "delete-projection")
    _open(window, job_id)
    _pending_slow_projection(window, job_id)
    assert window._state_load_in_flight
    window.workbench.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not window._state_load_in_flight
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_deleting_window_during_deferred_projection_releases_in_flight(client):
    app = client["app"]
    window = _fresh_window(client)
    job_id = _seed(client, "delete-window-projection")
    _open(window, job_id)
    _pending_slow_projection(window, job_id)
    assert window._state_load_in_flight
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not window._state_load_in_flight
