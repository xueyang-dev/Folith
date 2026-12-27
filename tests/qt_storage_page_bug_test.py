"""C-35 U-3: storage page path elision, calculating state, platform_ui label."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import platform_ui, settings_pages, style  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_long_paths_are_elided_with_full_text_in_tooltip(app):
    page = settings_pages.StoragePage(None)
    long_path = "/very/long/" + "segment/" * 20 + "data"
    page.path_label.setText(long_path)
    assert page.path_label.toolTip() == long_path
    assert isinstance(page.path_label, style.ElideLabel)
    assert len(page.cleanup_path_labels) == 3
    for label in page.cleanup_path_labels:
        assert isinstance(label, style.ElideLabel)
        assert label.toolTip() == label.fullText()
        assert label.toolTip() in page.cleanup_path_labels[0].toolTip() or label.text()


def test_usage_values_show_a_calculating_state(app):
    page = settings_pages.StoragePage(None)
    assert all("计算中" in label.text() for label in page.usage_values.values())
    page.apply({"data_dir": "/tmp/data", "log_dir": "/tmp/log",
                "jobs": 0, "projects": 0, "caches": 0, "logs": 0, "total": 0,
                "job_count": 0})
    assert all("0 B" in label.text() for label in page.usage_values.values())


def test_reveal_label_comes_from_platform_ui(app):
    page = settings_pages.StoragePage(None)
    assert platform_ui.file_manager_name() in page.reveal_button.text()
    assert "在 " in page.reveal_button.text() and " 中显示" in page.reveal_button.text()


def test_all_three_cleanup_paths_survive_apply(app):
    from folith.qt.settings_pages import cleanup_paths

    page = settings_pages.StoragePage(None)
    data = "/long/" + "path/" * 30
    log = "/logs/" + "deep/" * 30
    view = {"data_dir": data, "log_dir": log, "jobs": 0, "projects": 0,
            "caches": 0, "logs": 0, "total": 0, "job_count": 0}
    page.apply(view)
    expected = cleanup_paths(data, log)
    assert len(page.cleanup_path_labels) == len(expected) == 3
    for label, full in zip(page.cleanup_path_labels, expected):
        assert label.isVisible() or not label.isHidden()
        assert label.toolTip() == full


def test_long_paths_use_middle_elision(app):
    from PySide6.QtCore import Qt

    page = settings_pages.StoragePage(None)
    long_path = "/Volumes/" + "very-long-folder-" * 20 + "/Folith/data"
    assert page.path_label._mode == Qt.TextElideMode.ElideMiddle
    assert all(label._mode == Qt.TextElideMode.ElideMiddle
               for label in page.cleanup_path_labels)
    page.path_label.setText(long_path)
    page.path_label.resize(400, 20)
    app.processEvents()
    shown = page.path_label.text()
    assert "…" in shown, shown
    assert shown.endswith("Folith/data"), shown
    assert shown.startswith("/Volumes/"), shown


def test_storage_includes_other_and_keeps_cleanup_paths_collapsed(app):
    from folith.qt.setup_panel import DisclosureSection

    page = settings_pages.StoragePage(None)
    page.apply({"jobs": 100, "job_count": 1, "caches": 60, "other": 40, "total": 200})
    assert page.usage_values["other"].text() == "40 B"
    assert page.usage_values["total"].text() == "200 B"
    assert page.clear_button.isEnabled()
    assert sum(size for size, _ in page.usage_bar.sizes) == 200
    section = page.findChild(DisclosureSection)
    assert section.body.isHidden()
    section.button.click()
    assert not section.body.isHidden()
    page.apply({"total": 0})
    assert not page.clear_button.isEnabled()
    assert not any(size for size, _ in page.usage_bar.sizes)


def test_storage_feedback_stays_with_its_action(app, monkeypatch, tmp_path):
    from folith.qt import bootstrap, prompts, support

    class Runner:
        def submit(self, fn, *args, on_done, on_error, label):
            self.done = on_done
            self.failed = on_error

    runner = Runner()
    page = settings_pages.StoragePage(runner)
    monkeypatch.setattr(bootstrap, "automation", lambda: False)
    monkeypatch.setattr(prompts.ConfirmDialog, "ask", lambda *a, **kw: True)
    archive = str(tmp_path / "Folith.zip")
    monkeypatch.setattr(settings_pages.QFileDialog, "getSaveFileName", lambda *a: (archive, "Zip"))
    revealed = []
    page.revealRequested.connect(revealed.append)
    page.apply(dict(caches=2048, jobs=3072, total=5120))
    page._clear()
    assert not page.clear_button.isEnabled() and not page.cache_status.isHidden()
    runner.done(2048)
    runner.done(dict(jobs=3072, total=3072))
    assert support.human_size(2048) in page.cache_status.text()
    assert not page.clear_button.isEnabled()
    page._export()
    assert not page.export_button.isEnabled()
    runner.done(dict(files=3, path=archive, bytes=1024, skipped_snapshot_versions=["v1"]))
    assert page.export_button.isEnabled() and page.backup_status._tone == "warn"
    assert "Folith.zip" in page.backup_status.text() and "跳过" in page.backup_status.text()
    button = page.backup_status.action_button()
    button.click()
    assert revealed == [archive]
    page._export()
    runner.failed("磁盘空间不足", "")
    assert button.isHidden() and page.export_button.isEnabled()
    assert page.backup_status._tone == "danger"
    button.click()
    assert revealed == [archive]


def test_usage_segments_keep_small_categories_and_mirror_tooltips(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    bar = settings_pages.StorageBar()
    bar.resize(300, 40)
    bar.set_usage({"jobs": 999999, "logs": 1})
    bar.show()
    for direction in (Qt.LeftToRight, Qt.RightToLeft):
        bar.setLayoutDirection(direction)
        large, small = list(bar._segments())
        assert small[0].width() == 3
        assert large[0].width() + small[0].width() + 3 == bar.width()
        assert small[0].left() == (0 if direction == Qt.RightToLeft else 297)
        point = small[0].toRect().center()
        QTest.mouseMove(bar, point)
        assert "日志" in bar.toolTip()
        point.setX(3 if direction == Qt.RightToLeft else 296)
        QTest.mouseMove(bar, point)
        assert not bar.toolTip()
    bar.set_usage({})
    assert not list(bar._segments())
    bar.close()


def test_storage_legend_exposes_small_shares_and_resets(app):
    page = settings_pages.StoragePage(None)
    page.apply(dict(jobs=99999, logs=1, total=100000))
    logs = page.usage_chips["logs"]
    assert logs.toolTip() == logs.accessibleName()
    assert "1 B" in logs.toolTip() and "<0.1%" in logs.toolTip()
    page.apply(dict(jobs=75, logs=25, total=100))
    assert "25.0%" in logs.toolTip()
    page.apply({})
    assert "%" not in logs.toolTip()
    page.close()
