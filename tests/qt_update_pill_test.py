"""#518 UI: the sidebar pill, its release popover and the General switch."""
from __future__ import annotations

import json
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

from folith.qt import update_notice, update_pill  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def isolated_preferences(tmp_path, monkeypatch):
    """Keep QSettings off the developer's real preference store."""
    from PySide6.QtCore import QSettings

    from folith.qt import preferences

    store = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(preferences, "settings", lambda: store)
    return store


def _home():
    from folith.qt.views import HomeView

    return HomeView()


class _Runner:
    def __init__(self) -> None:
        self.labels: list[str] = []

    def submit(self, work, *, on_done=None, on_error=None, label=""):
        self.labels.append(label)
        if on_done is not None:
            on_done(work())
        return None


def _fake_window(tmp_path):
    return SimpleNamespace(home=_home(), paths=SimpleNamespace(data_dir=tmp_path))


def test_the_pill_stays_hidden_until_a_release_is_found(app):
    home = _home()
    assert home.update_pill.isHidden(), "no pill before the check has an answer"


def test_expanding_shows_highlights_release_date_and_actions(app):
    home = _home()
    update_pill.show(
        home, "9.9.9", "https://example.invalid/r",
        "## Highlights\n- **Faster** review\n- Fixed terminology",
        date="2026-12-10", on_dismiss=lambda _version: None)
    assert not home.update_pill.isHidden()
    assert "9.9.9" in home.update_pill.text()

    update_pill.toggle(home)
    popover = home._update_popover
    assert popover is not None and popover.isVisible(), "clicking the pill expands it"
    assert "9.9.9" in popover.title_label.text()
    notes = home._update_notes_view.toPlainText()
    assert "Faster review" in notes and "**" not in notes
    assert "2026-12-10" in home._update_date_label.text()
    assert not home._update_date_label.isHidden()
    assert home._update_link_button.isEnabled()
    # A second click collapses instead of stacking popovers.
    update_pill.toggle(home)
    assert not popover.isVisible()
    home.close()


def test_a_release_without_notes_still_offers_the_full_notes_link(app):
    home = _home()
    update_pill.show(home, "9.9.9", "https://example.invalid/r", "", date="")
    update_pill.toggle(home)
    assert home._update_notes_view.toPlainText().strip(), "the popover must not be blank"
    assert home._update_date_label.isHidden()
    update_pill.hide(home)
    home.close()


def test_later_hides_the_pill_and_reports_the_version(app):
    seen: list[str] = []
    home = _home()
    update_pill.show(home, "9.9.9", "https://example.invalid/r", "- x",
                     on_dismiss=seen.append)
    update_pill.toggle(home)
    home._update_later_button.click()
    assert seen == ["9.9.9"]
    assert home.update_pill.isHidden()
    assert not home._update_popover.isVisible()
    home.close()


def test_full_notes_go_through_the_shared_external_link_guard(app, monkeypatch):
    from folith.qt import settings_pages

    opened: list[str] = []
    monkeypatch.setattr(settings_pages, "_open_url", lambda url: opened.append(url) or True)
    home = _home()
    update_pill.show(home, "9.9.9", "https://example.invalid/r", "- x")
    assert update_pill.open_release(home) is True
    assert opened == ["https://example.invalid/r"]
    home.close()


def test_start_shows_the_pill_and_later_writes_the_dismissal(tmp_path, app, monkeypatch):
    """End to end through the real wiring: cold check -> pill -> Later -> cache."""
    from folith.qt import update_check

    monkeypatch.setattr(update_check, "disabled", lambda: False)
    monkeypatch.setattr("folith.qt.support.check_for_update", lambda _current: {
        "state": "newer", "latest": "9.9.9", "url": "https://example.invalid/r",
        "notes": "## Highlights\n- **New** thing", "date": "2026-12-10",
    })
    window = _fake_window(tmp_path)
    update_check.start(window, _Runner())
    assert not window.home.update_pill.isHidden()
    assert "9.9.9" in window.home.update_pill.text()

    update_pill.toggle(window.home)
    assert "New thing" in window.home._update_notes_view.toPlainText()
    window.home._update_later_button.click()
    assert window.home.update_pill.isHidden()
    payload = json.loads((tmp_path / "updates" / "update-notice.json").read_text())
    assert payload["dismissed"] == "9.9.9"
    assert payload["latest"] == "9.9.9"

    # The same version stays hidden on the next launch, with no request.
    assert update_notice.UpdateNotice(tmp_path).cached("0.8.7") is False
    window.home.close()


def test_the_about_switch_reflects_and_saves_the_preference(
        tmp_path, app, isolated_preferences, monkeypatch):
    from folith.qt import adapter, dialogs, i18n, preferences
    from folith.qt.workers import TaskRunner

    i18n.set_language("zh-CN")
    assert preferences.update_check_on_launch() is True, "enabled by default"
    dialog = dialogs.EngineDialog(adapter.EngineConfig(), TaskRunner())
    try:
        assert dialog.about_page.update_check_switch.isChecked() is True
        assert dialog.about_page.update_check_switch.accessibleName() == "启动时检查更新"

        assert dialog.about_page.isAncestorOf(dialog.about_page.update_check_switch)
        dialog.about_page.update_check_switch.setChecked(False)
        assert preferences.update_check_on_launch() is False

        # Saving the dialog preserves the live preference.
        class _Config:
            def save(self):
                pass

            def connection_problem(self):
                return ""

        monkeypatch.setattr(dialog, "_vision_problem", lambda: "")
        monkeypatch.setattr(dialog, "_apply_vision", lambda: None)
        monkeypatch.setattr(dialog, "_collect", lambda: _Config())
        monkeypatch.setattr(dialog, "accept", lambda: None)
        dialog._save()
        assert preferences.update_check_on_launch() is False
    finally:
        dialog.close()
