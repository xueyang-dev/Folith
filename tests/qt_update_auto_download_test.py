"""Tests for the opt-in 'Download updates automatically' preference (#518)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.desktop import updates  # noqa: E402
from folith.qt import (  # noqa: E402
    adapter,
    dialogs,
    i18n,
    preferences,
    style,
    support,
    update_check,
    update_notice,
)
from folith.qt.updater import UpdateController  # noqa: E402
from folith.qt.views import HomeView  # noqa: E402
from folith.qt.workers import TaskRunner  # noqa: E402


class _SyncRunner:
    def submit(self, fn, *args, on_done=None, on_error=None, on_progress=None, **kwargs):
        kwargs.pop("label", None)
        if on_progress:
            kwargs["on_progress"] = on_progress
        try:
            value = fn(*args, **kwargs)
        except Exception as exc:
            if on_error:
                on_error(str(exc), "")
        else:
            if on_done:
                on_done(value)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    style.apply_theme(instance, "light")
    return instance


@pytest.fixture()
def isolated_preferences(tmp_path, monkeypatch):
    monkeypatch.setenv(preferences.SETTINGS_DIR_ENV, str(tmp_path / "settings"))
    return tmp_path / "settings"


def test_auto_download_preference_defaults_off_and_persists(isolated_preferences):
    assert preferences.update_auto_download() is False
    preferences.set_update_auto_download(True)
    assert preferences.update_auto_download() is True
    preferences.set_update_auto_download(False)
    assert preferences.update_auto_download() is False


def test_general_settings_auto_download_switch_defaults_off_and_persists(
        app, isolated_preferences, monkeypatch):
    i18n.set_language("zh-CN")
    assert preferences.update_auto_download() is False
    dialog = dialogs.EngineDialog(adapter.EngineConfig(), TaskRunner())
    try:
        assert dialog.update_auto_download_switch.objectName() == "settingsUpdateAutoDownloadSwitch"
        assert dialog.update_auto_download_switch.accessibleName() == "自动下载更新"
        assert dialog.update_auto_download_switch.isChecked() is False

        emitted: list[bool] = []
        dialog.preferencesChanged.connect(lambda: emitted.append(True))

        # Toggling immediately persists the preference without requiring Save.
        dialog.update_auto_download_switch.setChecked(True)
        assert preferences.update_auto_download() is True
        assert emitted == [True]

        dialog.update_auto_download_switch.setChecked(False)
        assert preferences.update_auto_download() is False

        # _save() also persists the switch state.
        class _Config:
            def save(self):
                pass

            def connection_problem(self):
                return ""

        monkeypatch.setattr(dialog, "_vision_problem", lambda: "")
        monkeypatch.setattr(dialog, "_apply_vision", lambda: None)
        monkeypatch.setattr(dialog, "_collect", lambda: _Config())
        monkeypatch.setattr(dialog, "accept", lambda: None)
        dialog.update_auto_download_switch.blockSignals(True)
        dialog.update_auto_download_switch.setChecked(True)
        dialog.update_auto_download_switch.blockSignals(False)
        dialog._save()
        assert preferences.update_auto_download() is True
    finally:
        dialog.close()


def test_controller_check_only_auto_downloads_when_enabled(
        app, tmp_path, isolated_preferences, monkeypatch):
    downloaded: list[dict] = []
    restarted: list[bool] = []
    monkeypatch.setattr(updates, "windows_available", lambda: True)
    monkeypatch.setattr(support, "check_for_update", lambda _: {
        "state": "newer", "latest": "0.9.0", "notes": "Release notes", "url": "https://example.invalid/r"})
    monkeypatch.setattr(updates, "fetch_manifest", lambda _: {"size": 1024})
    monkeypatch.setattr(updates, "download", lambda manifest, *a, **k: (downloaded.append(manifest) or {"path": "ok.exe"}))

    # Default OFF: check stays in 'newer' without downloading.
    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    controller.restartRequested.connect(lambda: restarted.append(True))
    controller.check()
    assert controller.state == "newer"
    assert downloaded == []
    assert restarted == []

    # Enabled ON: check downloads automatically to 'ready', never restarts on its own.
    preferences.set_update_auto_download(True)
    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    controller.restartRequested.connect(lambda: restarted.append(True))
    controller.check()
    assert controller.state == "ready"
    assert len(downloaded) == 1
    assert controller.package == {"path": "ok.exe"}
    assert restarted == []


def test_controller_check_skips_auto_download_without_manifest(
        app, tmp_path, isolated_preferences, monkeypatch):
    preferences.set_update_auto_download(True)
    downloaded: list[bool] = []
    monkeypatch.setattr(updates, "windows_available", lambda: False)
    monkeypatch.setattr(support, "check_for_update", lambda _: {
        "state": "newer", "latest": "0.9.0", "notes": "Notes", "url": "https://example.invalid/r"})
    monkeypatch.setattr(updates, "download", lambda *a, **k: downloaded.append(True))

    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    controller.check()
    assert controller.state == "newer"
    assert controller.manifest is None
    assert downloaded == []


def test_launch_check_triggers_auto_download_and_syncs_pill_only_when_enabled(
        app, tmp_path, isolated_preferences, monkeypatch):
    i18n.set_language("zh-CN")
    monkeypatch.setattr(update_check, "disabled", lambda: False)
    monkeypatch.setattr(update_check, "environment_disabled", lambda: False)
    monkeypatch.setattr(support, "about_view", lambda: {"version": "0.8.7"})
    monkeypatch.setattr(updates, "windows_available", lambda: True)
    monkeypatch.setattr(updates, "fetch_manifest", lambda _: {"size": 2048})

    downloaded: list[str] = []
    monkeypatch.setattr(
        updates,
        "download",
        lambda manifest, *a, **k: (downloaded.append(str(manifest["size"])) or {"path": "verified.exe"}),
    )

    def _seed_cache(data_dir: Path) -> None:
        notice = update_notice.UpdateNotice(data_dir / "updates")
        notice.remember({
            "state": "newer",
            "latest": "0.9.0",
            "url": "https://github.com/xueyang-dev/Folith/releases/tag/v0.9.0",
            "notes": "## Highlights\n- Fast updates",
            "date": "2026-12-16",
        })

    # Default OFF: launch check displays the pill, does not download.
    off_dir = tmp_path / "off"
    _seed_cache(off_dir)
    home_off = HomeView()
    ctrl_off = UpdateController(_SyncRunner(), cache_dir=off_dir / "cache")
    win_off = SimpleNamespace(home=home_off, updates=ctrl_off, paths=SimpleNamespace(data_dir=off_dir))
    try:
        update_check.attach(win_off, _SyncRunner())
        assert not home_off.update_pill.isHidden()
        assert ctrl_off.state == "idle"
        assert downloaded == []
    finally:
        home_off.close()

    # Enabled ON: launch check seeds controller, downloads in background, syncs ready state to pill.
    preferences.set_update_auto_download(True)
    on_dir = tmp_path / "on"
    _seed_cache(on_dir)
    home_on = HomeView()
    ctrl_on = UpdateController(_SyncRunner(), cache_dir=on_dir / "cache")
    restarted: list[bool] = []
    ctrl_on.restartRequested.connect(lambda: restarted.append(True))
    win_on = SimpleNamespace(home=home_on, updates=ctrl_on, paths=SimpleNamespace(data_dir=on_dir))
    try:
        update_check.attach(win_on, _SyncRunner())
        assert ctrl_on.state == "ready"
        assert downloaded == ["2048"]
        assert not home_on.update_pill.isHidden()
        assert "重启" in home_on.update_pill.text()
        assert getattr(win_on, "_update_dialog", None) is None
        assert restarted == []
    finally:
        home_on.close()
