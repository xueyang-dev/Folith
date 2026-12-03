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
        win.close()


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
