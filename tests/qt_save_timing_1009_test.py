"""OC-280 / #1009: opt-in save segmentation timing in qt-client.log."""
from __future__ import annotations

import re
import time

import pytest
from PySide6.QtCore import QCoreApplication, QEvent

from qt_client_window_test import client, qt_app  # noqa: F401
from qt_save_edit_background_1009_test import _seed_job
from folith.qt import _save_timing, bootstrap
from folith.qt.selftest import open_job_and_wait

_STEP = re.compile(
    r"\[save-timing\] save=(\d+) step=(\S+) ms=([0-9.]+) gui=([01])\s*$")
_SUMMARY = re.compile(
    r"\[save-timing\] save=(\d+) summary reason=(\S+) gui_ms=([0-9.]+) "
    r"gui_steps=(\d+) top5=(.*)$")


@pytest.fixture(autouse=True)
def _reset_save_timing():
    _save_timing.reset()
    yield
    _save_timing.reset()


def _log_path():
    return bootstrap.current_paths().log_dir / "qt-client.log"


def _open_settled(window, app, job_id: str):
    open_job_and_wait(window, job_id)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        app.processEvents()
        if (not window._state_load_in_flight
                and window._cached_models is not None
                and not getattr(window, "_save_projection_in_flight", False)
                and not getattr(window, "_warmup_in_flight", False)):
            break
        time.sleep(0.005)
    window.timer.stop()
    return window.workbench


def _settle_save(window, app, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if (not window.edits_pending()
                and not window._state_load_in_flight
                and not getattr(window, "_save_projection_in_flight", False)
                and getattr(window, "_save_projection_pending", None) is None):
            app.processEvents()
            return
        time.sleep(0.005)
    raise AssertionError("save did not settle")


def _close_window(app, window) -> None:
    window.timer.stop()
    window._closing_accepted = True
    window.close()
    app.removeEventFilter(window)
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_save_timing_logs_segmented_steps_and_top5_summary(client, monkeypatch):  # noqa: F811
    app = client["app"]
    monkeypatch.setenv("FOLITH_SAVE_TIMING", "1")
    client["window"].timer.stop()
    job_id = _seed_job(client, ["甲。", "乙。", "丙。"])
    from folith.qt import window as window_module

    window = window_module.MainWindow(client["window"].config,
                                      client["window"].paths, None)
    window.show()
    app.processEvents()
    try:
        workbench = _open_settled(window, app, job_id)
        assert getattr(window, "_save_timing_installed", False)
        workbench.select_segment(1)
        app.processEvents()
        workbench.set_editor_text_for_test("乙的人工修改。")
        window.submit_edit(1)
        window.flush_edits_now()
        _settle_save(window, app)
    finally:
        _close_window(app, window)

    log_text = _log_path().read_text(encoding="utf-8")
    timing_lines = [line for line in log_text.splitlines()
                    if "[save-timing]" in line]
    records = []
    summaries = []
    for line in timing_lines:
        match = _STEP.search(line)
        if match:
            records.append(match)
            continue
        match = _SUMMARY.search(line)
        if match:
            summaries.append(match)
    assert summaries, timing_lines
    assert records, timing_lines
    summary = summaries[-1]
    save_seq = int(summary.group(1))
    same_save = [record for record in records if int(record.group(1)) == save_seq]
    names = {record.group(2) for record in same_save}
    expected = {
        "ui.submit_edit",
        "workbench.flush_draft",
        "workbench.show_saved_locally",
        "save.done_callback",
        "workbench.apply_saved_edit",
        "workbench.confirm_saved",
        "worker.write",
        "worker.save_projection",
        "save_projection.done_callback",
        "workbench.apply_projection",
        "workbench.render_runtime",
        "workbench.render_stage",
        "workbench.render_review",
        "workbench.render_delivery",
        "review_panel.apply",
        "table.update_rows",
    }
    assert expected <= names, sorted(expected - names)
    flags = {record.group(2): record.group(4) for record in same_save}
    assert flags["ui.submit_edit"] == "1"
    assert flags["workbench.apply_projection"] == "1"
    assert flags["save.done_callback"] == "1"
    assert flags["worker.write"] == "0"
    assert flags["worker.save_projection"] == "0"

    top5 = [part for part in summary.group(5).split(",") if part]
    assert len(top5) == 5, summary.group(0)
    top_names = [part.split(":", 1)[0] for part in top5]
    top_ms = [float(part.split(":", 1)[1]) for part in top5]
    assert all(name in names for name in top_names)
    assert top_ms == sorted(top_ms, reverse=True)


def test_save_timing_is_off_by_default_and_writes_no_records(client, monkeypatch):  # noqa: F811
    app = client["app"]
    monkeypatch.delenv("FOLITH_SAVE_TIMING", raising=False)
    job_id = _seed_job(client, ["甲。", "乙。"])
    window = client["window"]
    workbench = _open_settled(window, app, job_id)
    assert not getattr(window, "_save_timing_installed", False)
    workbench.select_segment(0)
    app.processEvents()
    workbench.set_editor_text_for_test("甲的修改。")
    window.submit_edit(0)
    window.flush_edits_now()
    _settle_save(window, app)

    log_path = _log_path()
    log_text = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    assert "[save-timing]" not in log_text


def test_save_timing_accepts_an_injected_log_sink(client, monkeypatch):  # noqa: F811
    app = client["app"]
    monkeypatch.setenv("FOLITH_SAVE_TIMING", "1")
    client["window"].timer.stop()
    lines: list[str] = []
    _save_timing.set_sink(lines.append)
    job_id = _seed_job(client, ["甲。", "乙。"])
    from folith.qt import window as window_module

    window = window_module.MainWindow(client["window"].config,
                                      client["window"].paths, None)
    window.show()
    app.processEvents()
    try:
        workbench = _open_settled(window, app, job_id)
        workbench.select_segment(0)
        app.processEvents()
        workbench.set_editor_text_for_test("甲的注入记录。")
        window.submit_edit(0)
        window.flush_edits_now()
        _settle_save(window, app)
    finally:
        _close_window(app, window)

    assert any("[save-timing]" in line and " step=" in line for line in lines)
    assert any("[save-timing]" in line and " summary " in line
               and " top5=" in line for line in lines)
