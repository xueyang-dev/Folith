"""#518 updated UI: unified Update Dialog, rich notes, progress and auto-download."""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication, QWidget

from folith.qt import preferences, update_dialog, update_notes, update_pill
from folith.qt.updater import UpdateController


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def isolated_preferences(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    store = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(preferences, "settings", lambda: store)
    return store


class _Runner:
    def __init__(self):
        self.labels = []

    def submit(self, fn, *args, on_done=None, on_error=None, on_progress=None, label="", **kwargs):
        self.labels.append(label)
        if on_progress:
            kwargs["on_progress"] = on_progress
        try:
            value = fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            if on_error:
                on_error(str(exc), "")
        else:
            if on_done:
                on_done(value)


def _controller(tmp_path, *, state="newer", latest="9.9.9", manifest=None, **attrs):
    controller = UpdateController(_Runner(), cache_dir=tmp_path / "cache")
    controller.state = state
    controller.latest = latest
    controller.url = "https://example.invalid/release"
    controller.date = "2026-12-15"
    controller.notes = "## Highlights\n\n- **Faster** review with `Crown`\n- [Notes](https://example.invalid/notes)"
    controller.manifest = manifest
    controller.message = "有新版本 9.9.9。"
    for key, value in attrs.items():
        setattr(controller, key, value)
    return controller


def test_markdown_html_renders_safe_rich_notes():
    rendered = update_notes.markdown_html(
        "## Highlights\n\n- **Faster** review with `Crown`\n"
        "- [Notes](https://example.invalid/notes)\n"
        "- [bad](javascript:alert(1))\n<script>alert(1)</script>")
    assert "<h2>Highlights</h2>" in rendered
    assert "<li><strong>Faster</strong> review with <code>Crown</code></li>" in rendered
    assert '<a href="https://example.invalid/notes">Notes</a>' in rendered
    assert "javascript:" not in rendered and "alert(1)" not in rendered.split("<h2>")[0]
    assert "<script" not in rendered.lower()
    assert update_notes.markdown_html("") == ""


def test_dialog_metadata_notes_and_primary_later_actions(app, tmp_path, monkeypatch):
    monkeypatch.setattr("folith.qt.support.about_view", lambda: {"version": "0.8.7"})
    controller = _controller(tmp_path, manifest={"size": int(86.4 * 1024 * 1024)})
    downloads, later = [], []
    monkeypatch.setattr(controller, "download", lambda: downloads.append(True))
    dialog = update_dialog.UpdateDialog(controller, on_later=later.append)
    try:
        assert dialog.title_label.text() == "发现新版本"
        assert dialog.version_label.text() == "Folith 9.9.9"
        assert dialog.metadata_label.text() == "当前 0.8.7 · 86.4 MB · 2026-12-15"
        assert "Faster" in dialog.notes_view.toPlainText()
        assert "Crown" in dialog.notes_view.toPlainText()
        assert not dialog.progress_section.isVisible() or not dialog.isVisible()
        assert dialog.secondary_button.text() == "稍后提醒"
        assert dialog.primary_button.text() == "下载并安装"
        dialog.primary_button.click()
        assert downloads == [True]
        dialog.secondary_button.click()
        assert later == ["9.9.9"]
    finally:
        dialog.close()


def test_dialog_progress_background_and_cancel_actions(app, tmp_path, monkeypatch):
    controller = _controller(tmp_path, state="downloading", manifest={"size": 100 * 1024 * 1024})
    controller.total = 100 * 1024 * 1024
    controller.received = 80 * 1024 * 1024
    dialog = update_dialog.UpdateDialog(controller)
    try:
        assert not dialog.progress_section.isHidden()
        assert dialog.status_label.text() == "正在下载 80%"
        assert dialog.progress_label.text() == "80.0 MB / 100.0 MB"
        assert dialog.progress_bar.value() == 80
        assert "经由 GitHub" in dialog.progress_hint.text()
        assert dialog.secondary_button.text() == "取消下载"
        assert dialog.primary_button.text() == "后台下载"
        dialog.show()
        dialog.primary_button.click()
        assert not dialog.isVisible(), "background download closes the dialog"
        assert controller.state == "downloading"

        cancelled = []
        monkeypatch.setattr(controller, "cancel", lambda: cancelled.append(True))
        dialog.refresh()
        dialog.secondary_button.click()
        assert cancelled == [True]
    finally:
        dialog.close()


def test_dialog_ready_restarts_and_fallback_opens_download_page(app, tmp_path, monkeypatch):
    controller = _controller(tmp_path, state="ready", manifest={"size": 100 * 1024 * 1024})
    dialog = update_dialog.UpdateDialog(controller)
    restarts = []
    controller.restartRequested.connect(lambda: restarts.append(True))
    try:
        assert dialog.secondary_button.text() == "稍后重启"
        assert dialog.primary_button.text() == "重启并更新"
        assert dialog.progress_bar.value() == 100
        dialog.primary_button.click()
        assert restarts == [True]
    finally:
        dialog.close()

    opened = []
    monkeypatch.setattr("folith.qt.settings_pages._open_url", lambda url: opened.append(url) or True)
    fallback = _controller(tmp_path, state="newer", manifest=None,
                           message="有新版本 9.9.9。 此版本尚未配置应用内更新。")
    dialog2 = update_dialog.UpdateDialog(fallback)
    try:
        assert not dialog2.fallback_label.isHidden()
        assert "尚未配置应用内更新" in dialog2.fallback_label.text()
        assert dialog2.secondary_button.text() == "稍后提醒"
        assert dialog2.primary_button.text() == "打开下载页"
        dialog2.primary_button.click()
        assert opened == ["https://example.invalid/release"]
    finally:
        dialog2.close()

    retry = _controller(tmp_path, state="download-failed", manifest={"size": 100})
    retried = []
    monkeypatch.setattr(retry, "download", lambda: retried.append(True))
    dialog3 = update_dialog.UpdateDialog(retry)
    try:
        assert dialog3.secondary_button.text() == "打开下载页"
        assert dialog3.primary_button.text() == "重试下载"
        dialog3.primary_button.click()
        assert retried == [True]
    finally:
        dialog3.close()


def test_auto_download_preference_is_off_by_default_and_used_by_controller(
        tmp_path, isolated_preferences, monkeypatch):
    assert preferences.auto_download_updates() is False
    preferences.set_auto_download_updates(True)
    assert preferences.auto_download_updates() is True

    from folith.desktop import updates
    from folith.qt import support

    controller = UpdateController(_Runner(), cache_dir=tmp_path / "cache")
    monkeypatch.setattr(updates, "windows_available", lambda: True)
    monkeypatch.setattr(updates, "fetch_manifest", lambda version: {"size": 4, "version": version})
    monkeypatch.setattr(support, "check_for_update", lambda current: {
        "state": "newer", "latest": "9.9.9", "url": "https://example.invalid/r",
        "notes": "## Highlights\n- New", "date": "2026-12-15"})
    downloads = []
    monkeypatch.setattr(controller, "download", lambda: downloads.append(controller.state))
    controller.check()
    assert controller.manifest == {"size": 4, "version": "9.9.9"}
    assert downloads == ["newer"], "auto-download runs only with the opt-in preference"

    preferences.set_auto_download_updates(False)
    controller2 = UpdateController(_Runner(), cache_dir=tmp_path / "cache2")
    downloads.clear()
    monkeypatch.setattr(controller2, "download", lambda: downloads.append(True))
    controller2.check()
    assert downloads == [], "default off must not download automatically"


def test_general_settings_exposes_auto_download_switch_off_by_default(
        app, tmp_path, isolated_preferences, monkeypatch):
    from folith.qt import adapter, dialogs, i18n
    from folith.qt.workers import TaskRunner

    i18n.set_language("zh-CN")
    dialog = dialogs.EngineDialog(adapter.EngineConfig(), TaskRunner())
    try:
        assert dialog.auto_download_switch.isChecked() is False
        assert dialog.auto_download_switch.accessibleName() == "自动下载更新"
        class _Config:
            def save(self):
                pass
            def connection_problem(self):
                return ""
        monkeypatch.setattr(dialog, "_vision_problem", lambda: "")
        monkeypatch.setattr(dialog, "_apply_vision", lambda: None)
        monkeypatch.setattr(dialog, "_collect", lambda: _Config())
        monkeypatch.setattr(dialog, "accept", lambda: None)
        dialog.auto_download_switch.setChecked(True)
        dialog._save()
        assert preferences.auto_download_updates() is True
    finally:
        dialog.close()


def test_sidebar_pill_opens_dialog_and_reflects_progress(app, tmp_path, monkeypatch):
    from folith.qt.views import HomeView

    host = QWidget()
    home = HomeView(host)
    controller = _controller(tmp_path, manifest={"size": 100 * 1024 * 1024})
    host.home = home
    host.updates = controller
    try:
        update_pill.show(home, "9.9.9", controller.url, controller.notes,
                         date=controller.date, on_dismiss=lambda version: None)
        assert not home.update_pill.isHidden()
        update_pill.show_progress(home, "9.9.9", "downloading",
                                  80 * 1024 * 1024, 100 * 1024 * 1024)
        assert "80%" in home.update_pill.text()
        update_pill.show_progress(home, "9.9.9", "ready", 100, 100)
        assert "✓" in home.update_pill.text()
        update_pill.toggle(home)
        dialog = getattr(host, "_update_dialog", None)
        assert isinstance(dialog, update_dialog.UpdateDialog)
        assert dialog.isVisible()
        assert dialog.primary_button.text() == "下载并安装"
        dialog.close()
    finally:
        home.close()
        host.close()

    opened = []
    monkeypatch.setattr("folith.qt.settings_pages._open_url", lambda url: opened.append(url) or True)
    assert dialog._open_url(QUrl("https://example.invalid/r")) is True
    assert opened == ["https://example.invalid/r"]


def test_about_check_update_opens_the_unified_dialog(app, tmp_path, monkeypatch):
    from folith.qt import settings_pages, support

    monkeypatch.setattr(support, "about_view", lambda: {"version": "0.8.7", "build": "test"})
    monkeypatch.setattr(support, "check_for_update", lambda current: {
        "state": "newer", "latest": "9.9.9", "url": "https://example.invalid/r",
        "notes": "## Highlights\n- **Faster** review", "date": "2026-12-15"})
    controller = UpdateController(_Runner(), cache_dir=tmp_path / "cache")
    page = settings_pages.AboutPage(_Runner(), updater=controller)
    try:
        page.check_update()
        dialog = getattr(page, "update_dialog", None)
        assert isinstance(dialog, update_dialog.UpdateDialog)
        assert dialog.isVisible()
        assert dialog.primary_button.text() in {"打开下载页", "下载并安装"}
        assert "Faster" in dialog.notes_view.toPlainText()
        dialog.close()
    finally:
        page.close()


def test_background_download_continues_and_reopening_shows_ready(app, tmp_path, monkeypatch):
    from folith.qt import update_check
    from folith.qt.views import HomeView

    host = QWidget()
    home = HomeView(host)
    controller = _controller(tmp_path, state="downloading",
                             manifest={"size": 100 * 1024 * 1024})
    controller.total = 100 * 1024 * 1024
    controller.received = 25 * 1024 * 1024
    host.home = home
    host.updates = controller
    host.paths = SimpleNamespace(data_dir=tmp_path)
    monkeypatch.setattr(update_check, "environment_disabled", lambda: False)
    update_check.sync_controller(host, controller)
    try:
        update_pill.show(home, "9.9.9", controller.url, controller.notes,
                         date=controller.date, on_dismiss=lambda version: None)
        update_pill.toggle(home)
        dialog = host._update_dialog
        assert dialog.isVisible()
        assert dialog.primary_button.text() == "后台下载"
        dialog.primary_button.click()
        assert not dialog.isVisible()
        assert controller.state == "downloading"

        controller.received = 100 * 1024 * 1024
        controller.state = "ready"
        controller.changed.emit()
        assert "✓" in home.update_pill.text()
        update_pill.toggle(home)
        assert host._update_dialog is dialog, "reopen reuses the same dialog"
        assert dialog.isVisible()
        assert dialog.primary_button.text() == "重启并更新"
        assert dialog.secondary_button.text() == "稍后重启"
        dialog.close()
    finally:
        home.close()
        host.close()
