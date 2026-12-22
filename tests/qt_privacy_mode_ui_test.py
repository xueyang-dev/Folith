"""Qt UI tests for #491: Privacy Mode toggles in Settings & Sidebar, persistent badge, and guards."""
from __future__ import annotations

import os
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtGui import QDesktopServices  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import core  # noqa: E402
from folith import local_models, privacy_mode  # noqa: E402
from folith.desktop import paths as desktop_paths  # noqa: E402
from folith.qt import adapter, dialogs, i18n, preferences, settings_pages, updater  # noqa: E402
from folith.qt.window import MainWindow  # noqa: E402
from folith.qt.workers import TaskRunner  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def isolated_ui(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    store = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(preferences, "settings", lambda: store)
    privacy_mode.set_enabled(False)
    i18n.set_language("zh-CN")
    yield tmp_path
    privacy_mode.set_enabled(False)
    i18n.set_language("zh-CN")


def test_sidebar_settings_and_persistent_badges_stay_in_sync_without_losing_tasks(
        app, isolated_ui):
    # Create a task first to verify toggling modes never loses tasks.
    job_id = "job-keep-me"
    st = core.new_job_state("important.docx")
    st["pairs"] = [{"source": "A", "target": "甲"}]
    core.save_job_state(job_id, st)

    paths = desktop_paths.DesktopPaths(
        data_dir=isolated_ui, log_dir=isolated_ui / "logs").ensure()
    win = MainWindow(adapter.EngineConfig(), paths)
    try:
        assert not privacy_mode.is_enabled()
        assert not win.home.privacy_control.is_enabled()
        assert win.home.privacy_badge.isHidden()
        assert win.workbench.privacy_badge.isHidden()

        # Toggle ON via sidebar switch -> both Home & Workbench persistent badges become visible!
        win.home.privacy_control.switch.setChecked(True)
        app.processEvents()
        assert privacy_mode.is_enabled() is True
        assert not win.home.privacy_badge.isHidden()
        assert not win.workbench.privacy_badge.isHidden()
        assert "仅本机" in win.home.privacy_badge.text_label.text()

        # Open Settings -> General switch mirrors ON state; toggling OFF syncs everything back!
        dlg = win._settings_form()
        win._settings_window = dlg
        try:
            assert dlg.privacy_mode_switch.isChecked() is True
            dlg.privacy_mode_switch.setChecked(False)
            app.processEvents()
            assert privacy_mode.is_enabled() is False
            assert not win.home.privacy_control.is_enabled()
            assert win.home.privacy_badge.isHidden()
            assert win.workbench.privacy_badge.isHidden()
        finally:
            dlg.close()

        # Task is completely intact after mode toggles.
        assert core.load_job_state(job_id)["filename"] == "important.docx"
    finally:
        win.timer.stop()
        win._closing_accepted = True
        win.close()
        app.removeEventFilter(win)
        win.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_updater_and_external_links_are_blocked_in_privacy_mode(
        app, isolated_ui, monkeypatch):
    privacy_mode.set_enabled(True)
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda u: opened.append(u.toString()) or True)

    # settings_pages._open_url blocks external URLs.
    assert settings_pages._open_url("https://github.com/xueyang-dev/Folith") is False
    assert opened == []

    # LocalModelsPanel._open_doc blocks external doc link and displays feedback.
    dlg = dialogs.EngineDialog(adapter.EngineConfig(), TaskRunner())
    try:
        panel = dlg.connection_library.local_models_panel
        panel._open_doc(local_models.LOCAL_SERVICES["ollama"]["doc_url"])
        assert opened == []
        assert not panel.feedback_label.isHidden()
        assert "隐私模式" in panel.feedback_label.text()
    finally:
        dlg.close()

    # UpdateController.check() refuses to contact GitHub/Sparkle when privacy mode is ON.
    ctrl = updater.UpdateController(TaskRunner(), cache_dir=isolated_ui / "cache")
    ctrl.check()
    assert ctrl.state == "failed"
    assert "隐私模式" in ctrl.message


@pytest.mark.parametrize("phase", ["in-flight", "before-completed", "off-then-on-before-completed"])
def test_gui_disable_invalidates_the_running_engine_audit(app, isolated_ui, monkeypatch, phase):
    import json
    import sys
    import threading
    import time
    from pathlib import Path
    from textwrap import dedent

    from folith.desktop import engine_supervisor
    from scripts import d0_fake_llm_server

    def wait_until(predicate):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("FOLITH_ENGINE_PROCESS", "1")
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(isolated_ui))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(isolated_ui / "logs"))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(isolated_ui))
    job_id = "qt-privacy-live-engine"
    filename = "example.txt"
    state = core.new_job_state(filename)
    state.update(target_lang="简体中文", enable_review=False, enable_annotate=False,
                 auto_term=False, use_tm=False, enable_understanding=False, report_enabled=False)
    core.save_job_state(job_id, state)
    core.save_source(job_id, b"First synthetic source line.\n\nSecond synthetic source line.")

    log = isolated_ui / "gateway.jsonl"
    server = d0_fake_llm_server.serve(0, str(log), 0)
    entered_request, release_request = threading.Event(), threading.Event()
    during_finish = phase != "in-flight"
    if not during_finish:
        class HeldGateway(server.RequestHandlerClass):
            def do_POST(self):
                entered_request.set()
                if release_request.wait(timeout=60):
                    super().do_POST()
                else:
                    self._send(500, {"error": {"message": "test did not release the request"}})
        server.RequestHandlerClass = HeldGateway

    # The completion cases insert a scheduling barrier. This runs the real child
    # entry in the supervised process and parks its worker after the pipeline
    # returns, while the GUI still sees an active job.
    entered_finish = isolated_ui / "finishing"
    release_finish = isolated_ui / "release-finish"
    if during_finish:
        entry = isolated_ui / "engine_barrier.py"
        entry.write_text(dedent(f"""
            import sys
            import time
            from pathlib import Path
            sys.path.insert(0, {str(root)!r})
            from folith.desktop import engine_host
            from folith.qt.app import main

            run_engine = engine_host._run
            def with_completion_barrier(request, reader):
                import core
                run_pipeline = core.run_job_pipeline
                def held_pipeline(*args, **kwargs):
                    result = run_pipeline(*args, **kwargs)
                    Path({str(entered_finish)!r}).touch()
                    deadline = time.monotonic() + 60
                    while not Path({str(release_finish)!r}).exists():
                        if time.monotonic() >= deadline:
                            raise RuntimeError("test did not release the pipeline")
                        time.sleep(0.02)
                    return result
                core.run_job_pipeline = held_pipeline
                return run_engine(request, reader)
            engine_host._run = with_completion_barrier
            raise SystemExit(main())
            """), encoding="utf-8")
        engine_supervisor.set_launch_command([sys.executable, str(entry)])

    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    paths = desktop_paths.DesktopPaths(isolated_ui, isolated_ui / "logs").ensure()
    config = adapter.EngineConfig(
        provider="Local Gateway", model="d0-fake-model",
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        enable_review=False, enable_annotate=False, auto_term=False, use_tm=False,
        enable_understanding=False, enable_report=False)
    win = MainWindow(config, paths)
    dlg = None
    try:
        win.show()
        win.home.privacy_control.switch.click()
        assert privacy_mode.is_enabled()
        win.open_job(job_id)
        assert wait_until(lambda: win._current_job_id == job_id and not win._opening_job_id)
        win.start_or_resume()
        ready = entered_finish.exists if during_finish else entered_request.is_set
        assert wait_until(ready), core.load_runtime_state(job_id)
        assert job_id in engine_supervisor.active_jobs()
        assert core.load_runtime_state(job_id)["status"] in core.RUNTIME_ACTIVE_STATUSES
        dlg = win._settings_form()
        win._settings_window = dlg
        assert dlg.privacy_mode_switch.isChecked()
        dlg.privacy_mode_switch.click()
        assert not privacy_mode.is_enabled()
        saved_mode = json.loads((isolated_ui / "privacy_mode.json").read_text(encoding="utf-8"))
        assert saved_mode["enabled"] is False
        assert saved_mode["disable_id"]
        if phase == "off-then-on-before-completed":
            dlg.privacy_mode_switch.click()
            assert privacy_mode.is_enabled()
        release_request.set()
        release_finish.touch()
        assert wait_until(lambda: job_id not in engine_supervisor.active_jobs())
        assert core.load_runtime_state(job_id)["status"] == "completed"
        state = core.load_job_state(job_id)
        assert state["p2_done"] and state["pairs"]
        requests = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        audit = state["privacy_audit"]
        assert audit["local_call_count"] == len(requests) > 0
        assert audit["disable_id"] != saved_mode["disable_id"]
        assert audit["non_local_call_count"] == 0
        assert audit["privacy_mode_started"] and audit["coverage_complete"]
        assert audit["privacy_mode_only"] is False
        assert audit["fully_local"] is False
        assert state["privacy_mode_record"]["label"] == "standard"
    finally:
        release_request.set()
        release_finish.touch()
        engine_supervisor.shutdown_all(budget=2.0)
        engine_supervisor.set_launch_command(None)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        if dlg is not None:
            dlg.close()
        win._closing_accepted = True
        win.timer.stop()
        win.close()
        app.removeEventFilter(win)
        from PySide6.QtCore import QCoreApplication, QEvent
        win.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
