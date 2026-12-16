"""Tests for the focused UpdateDialog, background download handoff, and HTML notes (#518)."""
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
from PySide6.QtCore import QUrl  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.desktop import updates  # noqa: E402
from folith.qt import i18n, settings_pages, style, update_check, update_notes  # noqa: E402
from folith.qt.update_dialog import UpdateDialog  # noqa: E402
from folith.qt.updater import UpdateController  # noqa: E402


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


def test_format_bytes_and_render_html_sanitize():
    assert update_notes.format_bytes(512) == "512 B"
    assert update_notes.format_bytes(2048) == "2.0 KB"
    assert update_notes.format_bytes(82 * 1024 * 1024) == "82.0 MB"
    assert update_notes.format_bytes(2 * 1024 * 1024 * 1024) == "2.00 GB"

    md = (
        "## Highlights\n\n"
        "Welcome to **Folith** `0.9.0`!\n\n"
        "- Built with *Markdown*\n"
        "- [Release](https://github.com/xueyang-dev/Folith/releases)\n"
        "- [Bad](javascript:alert(1))\n"
        "<script>alert('xss')</script>\n"
    )
    rendered = update_notes.render_html(md)
    assert "<b>Folith</b>" in rendered
    assert "<code " in rendered and "0.9.0</code>" in rendered
    assert "<i>Markdown</i>" in rendered
    assert 'href="https://github.com/xueyang-dev/Folith/releases"' in rendered
    assert "javascript:" not in rendered
    assert "<script" not in rendered and "alert('xss')" not in rendered


def test_dialog_displays_metadata_progress_background_download_and_restart(app, tmp_path, monkeypatch):
    i18n.set_language("zh-CN")
    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    controller.latest = "0.9.0"
    controller.url = "https://github.com/xueyang-dev/Folith/releases/tag/v0.9.0"
    controller.notes = "## 更新亮点\n- 支持 **一键更新** `0.9.0`\n- 后台下载不打断翻译"
    controller.date = "2026-12-15"
    controller.manifest = {"size": int(274.5 * 1024 * 1024)}
    controller.state = "newer"

    dismissed: list[str] = []
    dialog = UpdateDialog(controller, on_dismiss=dismissed.append)
    try:
        assert "0.9.0" in dialog.version_label.text()
        assert "274.5 MB" in dialog.meta_label.text()
        assert "2026-12-15" in dialog.meta_label.text()
        assert dialog.secondary_button.text() == "稍后提醒"
        assert dialog.primary_button.text() == "下载并安装"
        assert "0.9.0" in dialog.notes_view.toPlainText()
        assert "**" not in dialog.notes_view.toPlainText()

        # Simulate active download progress (29%: 82.0 MB / 274.5 MB).
        controller.state = "downloading"
        controller.total = int(274.5 * 1024 * 1024)
        controller.received = int(82.0 * 1024 * 1024)
        controller.changed.emit()

        assert not dialog.progress_block.isHidden()
        assert "29%" in dialog.progress_status.text()
        assert "82.0 MB / 274.5 MB" == dialog.progress_bytes.text()
        assert "GitHub" in dialog.progress_hint.text()
        assert "关掉窗口也会继续下载" in dialog.progress_hint.text()
        assert dialog.secondary_button.text() == "取消下载"
        assert dialog.primary_button.text() == "后台下载"

        # Clicking "后台下载" closes the dialog without cancelling the download.
        dialog.present()
        assert dialog.isVisible()
        dialog.primary_button.click()
        assert not dialog.isVisible()
        assert controller.state == "downloading"

        # When verified and ready, primary button restarts to update.
        controller.state = "ready"
        controller.changed.emit()
        assert dialog.progress_bar.value() == 100
        assert dialog.secondary_button.text() == "稍后重启"
        assert dialog.primary_button.text() == "重启并更新"
        restarted: list[bool] = []
        controller.restartRequested.connect(lambda: restarted.append(True))
        dialog.primary_button.click()
        assert restarted == [True]
    finally:
        dialog.close()


def test_dialog_fallback_without_manifest_and_later_dismiss(app, tmp_path, monkeypatch):
    i18n.set_language("zh-CN")
    opened: list[str] = []
    monkeypatch.setattr(settings_pages, "_open_url", lambda url: opened.append(url) or True)

    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    controller.latest = "0.9.0"
    controller.url = "https://github.com/xueyang-dev/Folith/releases/tag/v0.9.0"
    controller.notes = "Notes with [link](https://example.invalid/doc)"
    controller.date = "2026-12-15"
    controller.manifest = None
    controller.state = "newer"

    dismissed: list[str] = []
    dialog = UpdateDialog(controller, on_dismiss=dismissed.append)
    try:
        assert "MB" not in dialog.meta_label.text()
        assert "2026-12-15" in dialog.meta_label.text()
        assert dialog.primary_button.text() == "打开下载页"
        assert dialog.secondary_button.text() == "稍后提醒"

        # Clicking an external link in notes uses the shared guard.
        dialog._open_link(QUrl("https://example.invalid/doc"))
        assert opened == ["https://example.invalid/doc"]

        dialog.primary_button.click()
        assert opened[-1] == controller.url

        dialog.secondary_button.click()
        assert dismissed == ["0.9.0"]
    finally:
        dialog.close()


def test_dialog_failed_and_cancelled_retry_states(app, tmp_path):
    i18n.set_language("zh-CN")
    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    controller.latest = "0.9.0"
    controller.url = "https://github.com/xueyang-dev/Folith/releases/tag/v0.9.0"
    controller.manifest = {"size": 1024}

    retried: list[bool] = []
    controller.download = lambda: retried.append(True)

    dialog = UpdateDialog(controller)
    try:
        controller.state = "download-failed"
        controller.message = "更新下载失败，请重试。"
        controller.changed.emit()
        assert dialog.secondary_button.text() == "打开下载页"
        assert dialog.primary_button.text() == "重试下载"
        dialog.primary_button.click()
        assert retried == [True]

        controller.state = "cancelled"
        controller.changed.emit()
        assert dialog.primary_button.text() == "重试下载"
    finally:
        dialog.close()


def test_sidebar_pill_syncs_background_download_and_reopens_dialog(app, tmp_path, monkeypatch):
    from folith.qt.views import HomeView

    i18n.set_language("zh-CN")
    monkeypatch.setattr(update_check, "environment_disabled", lambda: False)
    monkeypatch.setattr(updates, "windows_available", lambda: False)

    home = HomeView()
    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    window = SimpleNamespace(
        home=home,
        updates=controller,
        paths=SimpleNamespace(data_dir=tmp_path),
    )
    update_check.sync_controller(window, controller)
    try:
        controller.latest = "0.9.0"
        controller.url = "https://github.com/xueyang-dev/Folith/releases/tag/v0.9.0"
        controller.notes = "## Highlights\n- Faster updates"
        controller.date = "2026-12-15"
        controller.manifest = {"size": 100 * 1024 * 1024}
        controller.state = "downloading"
        controller.total = 100 * 1024 * 1024
        controller.received = 42 * 1024 * 1024
        controller.changed.emit()

        assert not home.update_pill.isHidden()
        assert "42%" in home.update_pill.text()

        # Clicking the pill reopens the dedicated UpdateDialog.
        home.update_pill.click()
        dialog = getattr(window, "_update_dialog", None)
        assert dialog is not None and dialog.isVisible()
        assert "42%" in dialog.progress_status.text()

        # Ready state updates the pill to prompt restart.
        controller.state = "ready"
        controller.changed.emit()
        assert "重启" in home.update_pill.text()
        dialog.close()
    finally:
        home.close()


def test_about_page_opens_update_dialog(app, tmp_path):
    i18n.set_language("zh-CN")
    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    controller.latest = "0.9.0"
    controller.notes = "## Highlights\n- Polish"
    controller.state = "newer"

    page = settings_pages.AboutPage(controller.runner, updater=controller)
    try:
        assert not page.update_dialog_button.isHidden()
        dialog = page.open_update_dialog()
        assert dialog.isVisible()
        assert "0.9.0" in dialog.version_label.text()
        dialog.close()
    finally:
        page.close()


def test_compact_card_supports_close_details_and_one_click_start(app, tmp_path, monkeypatch):
    from folith.qt import update_notice
    from folith.qt.views import HomeView

    i18n.set_language("zh-CN")
    monkeypatch.setattr(update_check, "environment_disabled", lambda: False)
    monkeypatch.setattr(updates, "windows_available", lambda: True)
    monkeypatch.setattr(updates, "fetch_manifest", lambda _v: {"size": 10 * 1024 * 1024})
    started_downloads: list[bool] = []

    home = HomeView()
    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    controller.download = lambda: started_downloads.append(True)
    notice = update_notice.UpdateNotice(tmp_path / "updates")
    notice.latest = "0.9.0"
    notice.url = "https://github.com/xueyang-dev/Folith/releases/tag/v0.9.0"
    notice.raw_notes = "## Highlights\n- Lightweight card"
    notice.notes = "Lightweight card"
    notice.date = "2026-12-15"
    window = SimpleNamespace(
        home=home,
        updates=controller,
        paths=SimpleNamespace(data_dir=tmp_path),
    )
    try:
        update_check._show(window, notice)
        card = home.update_pill
        assert not card.isHidden()
        assert "0.9.0" in card.text()
        assert not card.close_button.isHidden()
        assert card.detail_button.text() == "查看详情"
        assert card.action_button.text() == "开始更新"

        # Clicking "开始更新" starts downloading directly without popping up UpdateDialog.
        card.action_button.click()
        assert started_downloads == [True]
        assert getattr(window, "_update_dialog", None) is None

        # Clicking "查看详情" expands the full UpdateDialog.
        card.detail_button.click()
        dialog = getattr(window, "_update_dialog", None)
        assert dialog is not None and dialog.isVisible()
        dialog.close()

        # Clicking the inline "×" button hides the card and persists dismissal.
        card.close_button.click()
        assert card.isHidden()
        assert notice.dismisses("0.9.0") is True
    finally:
        home.close()


def test_malformed_markdown_link_falls_back_to_plain_label_and_dialog_opens(app, tmp_path):
    i18n.set_language("zh-CN")
    md = (
        "## Highlights\n\n"
        "- See [broken](http://[bad) and [good](https://github.com/xueyang-dev/Folith/releases)\n"
        "- Escaped [<tag>](http://[bad)\n"
    )
    rendered = update_notes.render_html(md)
    assert "broken" in rendered
    assert "http://[bad" not in rendered
    assert 'href="https://github.com/xueyang-dev/Folith/releases"' in rendered
    assert "&lt;tag&gt;" in rendered and "<tag>" not in rendered

    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    controller.latest = "0.9.0"
    controller.url = "https://github.com/xueyang-dev/Folith/releases/tag/v0.9.0"
    controller.notes = md
    controller.state = "newer"

    dialog = UpdateDialog(controller)
    try:
        dialog.present()
        assert dialog.isVisible()
        plain = dialog.notes_view.toPlainText()
        assert "broken" in plain
        assert "good" in plain
    finally:
        dialog.close()


def test_sidebar_card_updates_on_download_failed_and_cancelled(app, tmp_path, monkeypatch):
    from folith.qt.views import HomeView

    i18n.set_language("zh-CN")
    monkeypatch.setattr(update_check, "environment_disabled", lambda: False)
    monkeypatch.setattr(updates, "windows_available", lambda: False)

    home = HomeView()
    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    retried: list[bool] = []
    controller.download = lambda: retried.append(True)
    window = SimpleNamespace(
        home=home,
        updates=controller,
        paths=SimpleNamespace(data_dir=tmp_path),
    )
    update_check.sync_controller(window, controller)
    try:
        controller.latest = "0.9.0"
        controller.url = "https://github.com/xueyang-dev/Folith/releases/tag/v0.9.0"
        controller.manifest = {"size": 100 * 1024 * 1024}

        # Active download shows 42% progress bar and hides close button.
        controller.state = "downloading"
        controller.total = 100 * 1024 * 1024
        controller.received = 42 * 1024 * 1024
        controller.changed.emit()
        card = home.update_pill
        assert "42%" in card.text()
        assert not card.progress_bar.isHidden()
        assert card.close_button.isHidden()

        # Download failure clears progress, shows failure state, allows detail/retry/close.
        controller.state = "download-failed"
        controller.message = "更新下载失败，请重试。"
        controller.changed.emit()
        assert not card.isHidden()
        assert "42%" not in card.text()
        assert "失败" in card.text()
        assert card.progress_bar.isHidden()
        assert not card.close_button.isHidden()
        assert not card.detail_button.isHidden()
        assert not card.action_button.isHidden()
        assert card.action_button.text() == "重试下载"

        # Clicking detail opens the dialog without wiping failed state; retry invokes download().
        card.detail_button.click()
        dialog = getattr(window, "_update_dialog", None)
        assert dialog is not None and dialog.isVisible()
        assert controller.state == "download-failed"
        dialog.close()

        card.action_button.click()
        assert retried == [True]

        # Back to downloading, then cancelled: clears progress, shows cancelled state.
        controller.state = "downloading"
        controller.received = 60 * 1024 * 1024
        controller.changed.emit()
        assert "60%" in card.text()

        controller.state = "cancelled"
        controller.message = "下载已取消。"
        controller.changed.emit()
        assert not card.isHidden()
        assert "60%" not in card.text()
        assert "取消" in card.text()
        assert card.progress_bar.isHidden()
        assert not card.close_button.isHidden()
        assert not card.detail_button.isHidden()
        assert card.action_button.text() == "重试下载"
    finally:
        home.close()


def test_windows_one_click_start_opens_fallback_dialog_when_manifest_unavailable(
        app, tmp_path, monkeypatch):
    from folith.qt import update_notice
    from folith.qt.views import HomeView

    i18n.set_language("zh-CN")
    monkeypatch.setattr(update_check, "environment_disabled", lambda: False)
    monkeypatch.setattr(updates, "windows_available", lambda: True)
    fetch_calls: list[str] = []

    def fail_manifest(version):
        fetch_calls.append(version)
        raise updates.UpdateError("Release manifest missing")

    monkeypatch.setattr(updates, "fetch_manifest", fail_manifest)

    home = HomeView()
    controller = UpdateController(_SyncRunner(), cache_dir=tmp_path)
    notice = update_notice.UpdateNotice(tmp_path / "updates")
    notice.latest = "0.9.0"
    notice.url = "https://github.com/xueyang-dev/Folith/releases/tag/v0.9.0"
    notice.raw_notes = "## Highlights\n- Fallback test"
    notice.notes = "Fallback test"
    notice.date = "2026-12-16"
    window = SimpleNamespace(
        home=home,
        updates=controller,
        paths=SimpleNamespace(data_dir=tmp_path),
    )
    update_check.sync_controller(window, controller, notice=notice)
    try:
        update_check._show(window, notice)
        home.update_pill.action_button.click()

        # Manifest failure must surface feedback via the fallback UpdateDialog once.
        assert fetch_calls == ["0.9.0"]
        dialog = getattr(window, "_update_dialog", None)
        assert dialog is not None and dialog.isVisible()
        assert dialog.primary_button.text() == "打开下载页"
        assert "尚未配置应用内更新" in controller.message
        dialog.close()
    finally:
        home.close()
