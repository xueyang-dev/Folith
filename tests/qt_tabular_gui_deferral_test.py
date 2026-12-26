"""Offscreen Qt tests for deferring all 7 tabular/KV formats from GUI import (#1098).

Verifies:
1. All 7 tabular/KV formats (8 suffixes) live in GUI_DEFERRED_TABULAR_SUFFIXES,
   GUI_SOURCE_SUFFIXES returns to the original 6, CLI SOURCE_SUFFIXES is unchanged,
   and the refusal message applies to all 7 formats without mentioning column mapping.
2. Every GUI entry point (file picker, drag-and-drop, batch import, Finder open)
   refuses tabular/KV files with the exact same notice string.
3. A CLI-created tabular task opens in GUI without crashing, lets the user inspect
   and edit translations, and shows '原格式文件请用命令行导出' on the delivery page.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
os.environ["FOLITH_EXIT_FORCE_PROMPT"] = "0"

pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, QMimeData, QPointF, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog  # noqa: E402

import core  # noqa: E402
from folith.application import job_config  # noqa: E402
from folith.desktop.paths import resolve_paths  # noqa: E402
from folith.qt import adapter  # noqa: E402
from folith.qt import window as window_module  # noqa: E402
from folith.qt.selftest import open_job_and_wait  # noqa: E402
from folith.tabular import pipeline as tab_pipe  # noqa: E402
from tests.qt_workers import drain_job_workers  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _build_window(qapp, tmp_path, monkeypatch):
    data = tmp_path / "jobs"
    data.mkdir(parents=True, exist_ok=True)
    for key in ("FOLITH_OUTPUT_DIR", "FOLITH_DESKTOP_DATA_DIR"):
        monkeypatch.setenv(key, str(data))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FOLITH_SKIP_ONBOARDING", "1")
    monkeypatch.setattr(core, "OUTPUT_DIR", data)

    cfg = adapter.EngineConfig(
        provider="自定义中转站", model="stub-model", api_key="stub-key", target_lang="简体中文"
    )
    win = window_module.MainWindow(cfg, resolve_paths(), None)
    win.resize(1280, 800)
    win.show()
    qapp.processEvents()
    return win, data


def _close_window(qapp, win):
    win.timer.stop()
    win._closing_accepted = True
    drain_job_workers(core)
    win.close()
    qapp.removeEventFilter(win)
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def test_all_7_tabular_formats_deferred_from_gui_and_message_is_generic():
    expected_deferred = (".csv", ".tsv", ".json", ".po", ".rpy", ".yaml", ".yml", ".xlsx")
    assert job_config.GUI_DEFERRED_TABULAR_SUFFIXES == expected_deferred
    assert job_config.GUI_SOURCE_SUFFIXES == (".pdf", ".docx", ".epub", ".txt", ".md", ".markdown")
    assert adapter.SUPPORTED_SUFFIXES == job_config.GUI_SOURCE_SUFFIXES
    for ext in expected_deferred:
        assert ext in job_config.SOURCE_SUFFIXES
        msg = job_config.gui_source_suffix_problem(f"sample{ext}")
        assert msg == job_config.GUI_DEFERRED_TABULAR_MESSAGE
        assert "列映射" not in msg
        assert "不支持" in msg


def test_gui_file_picker_refuses_tabular_with_unified_notice(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        target = tmp_path / "strings.json"
        target.write_text('{"a": "Hello"}\n', encoding="utf-8")
        monkeypatch.setattr(window_module, "_automation", lambda: False)
        monkeypatch.setattr(
            QFileDialog,
            "getOpenFileNames",
            staticmethod(lambda *a, **kw: ([str(target)], "")),
        )
        win.choose_import()
        qapp.processEvents()
        assert win.last_notice() == job_config.GUI_DEFERRED_TABULAR_MESSAGE
    finally:
        _close_window(qapp, win)


def test_gui_drag_and_drop_refuses_tabular_with_unified_notice(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        target = tmp_path / "dialog.rpy"
        target.write_text('translate zh strings:\n    old "Hi"\n    new ""\n', encoding="utf-8")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(target))])
        event = QDropEvent(
            QPointF(win.home.rect().center()),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win.home.dropEvent(event)
        qapp.processEvents()
        assert win.last_notice() == job_config.GUI_DEFERRED_TABULAR_MESSAGE
    finally:
        _close_window(qapp, win)


def test_gui_batch_import_refuses_tabular_with_unified_notice(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        f1 = tmp_path / "messages.po"
        f2 = tmp_path / "config.yaml"
        f1.write_text('msgid "Hi"\nmsgstr ""\n', encoding="utf-8")
        f2.write_text("title: Hello\n", encoding="utf-8")
        win.import_paths([str(f1), str(f2)])
        qapp.processEvents()
        assert win.last_notice() == job_config.GUI_DEFERRED_TABULAR_MESSAGE
    finally:
        _close_window(qapp, win)


def test_gui_finder_open_refuses_tabular_with_unified_notice(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        target = tmp_path / "table.csv"
        target.write_text("id,source,target\n1,Hello,\n", encoding="utf-8")
        win.open_external_files([str(target)])
        qapp.processEvents()
        assert win.last_notice() == job_config.GUI_DEFERRED_TABULAR_MESSAGE
    finally:
        _close_window(qapp, win)


def test_cli_created_tabular_job_opens_edits_and_guides_cli_export_in_gui(qapp, tmp_path, monkeypatch):
    win, data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        csv_bytes = (
            "id,source,target\n"
            "k1,Hello {0},\n"
            "k2,Quit game,\n"
        ).encode("utf-8")
        mapping = {"has_header": True, "columns": {0: "id", 1: "source", 2: "target"}}
        paras, _skipped, facts = tab_pipe.extract_tabular_source("ui.csv", csv_bytes, mapping=mapping)
        tab = tab_pipe.build_tabular_state(facts)
        job_id = "cli-tabular-gui-open"
        state = core.new_job_state("ui.csv")
        state["paras"] = list(paras)
        state["source_paragraphs"] = list(paras)
        state["tabular"] = tab
        state["p1_done"] = True
        state["p2_done"] = True
        state["target_lang"] = "简体中文"
        state["delivery_config"]["deliver_original_tabular"] = True
        state["pairs"] = [
            {
                "source": "Hello {0}",
                "target": "你好 {0}",
                "initial_target": "",
                "reviewed": True,
                "review_status": "reviewed",
                "external_segment": {"external_id": tab["unit_ids"][0]},
            },
            {
                "source": "Quit game",
                "target": "退出游戏",
                "initial_target": "",
                "reviewed": True,
                "review_status": "reviewed",
                "external_segment": {"external_id": tab["unit_ids"][1]},
            },
        ]
        core.save_source(job_id, csv_bytes)
        core.save_job_state(job_id, state)

        # Open CLI-created tabular task in GUI without crashing
        open_job_and_wait(win, job_id)
        wb = win.workbench
        assert wb.job_id == job_id

        # Inspect & edit translation directly inside the GUI workbench editor
        wb._locate_segment(1)
        qapp.processEvents()
        assert wb.target_edit.toPlainText() == "退出游戏"
        assert not wb.target_edit.isReadOnly()
        wb.target_edit.setPlainText("离开游戏")
        qapp.processEvents()
        wb.save_and_next()
        deadline = time.monotonic() + 5.0
        while core.load_job_state(job_id)["pairs"][1]["target"] != "离开游戏" and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        assert core.load_job_state(job_id)["pairs"][1]["target"] == "离开游戏"

        # Delivery page shows CLI export guidance for tabular jobs
        deadline = time.monotonic() + 5.0
        notice_text = wb.delivery.original_layout_notice.text()
        while "原格式文件请用命令行导出" not in notice_text and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
            notice_text = wb.delivery.original_layout_notice.text()
        assert "原格式文件请用命令行导出" in notice_text, repr(notice_text)
    finally:
        _close_window(qapp, win)


def _wait_for_notice_containing(qapp, win, needle: str, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        msg = win.last_notice()
        if needle in msg:
            return msg
        time.sleep(0.02)
    return win.last_notice()


def _assert_mixed_notice(msg: str, *, created_name: str, skipped_name: str) -> None:
    assert "已创建 1 个新任务" in msg, msg
    assert created_name in msg, msg
    assert skipped_name in msg, msg
    assert job_config.GUI_DEFERRED_TABULAR_MESSAGE in msg, msg


def test_mixed_file_picker_combines_created_and_deferred_notice(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        good = tmp_path / "chapter.txt"
        good.write_text("Hello world.\n", encoding="utf-8")
        bad = tmp_path / "strings.json"
        bad.write_text('{"a": "Hello"}\n', encoding="utf-8")
        monkeypatch.setattr(window_module, "_automation", lambda: False)
        monkeypatch.setattr(
            QFileDialog,
            "getOpenFileNames",
            staticmethod(lambda *a, **kw: ([str(good), str(bad)], "")),
        )
        win.choose_import()
        msg = _wait_for_notice_containing(qapp, win, "已创建 1 个新任务")
        _assert_mixed_notice(msg, created_name="chapter.txt", skipped_name="strings.json")
    finally:
        _close_window(qapp, win)


def test_mixed_drag_and_drop_combines_created_and_deferred_notice(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        good = tmp_path / "story.txt"
        good.write_text("Once upon a time.\n", encoding="utf-8")
        bad = tmp_path / "dialog.rpy"
        bad.write_text('translate zh strings:\n    old "Hi"\n    new ""\n', encoding="utf-8")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(good)), QUrl.fromLocalFile(str(bad))])
        event = QDropEvent(
            QPointF(win.home.rect().center()),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win.home.dropEvent(event)
        msg = _wait_for_notice_containing(qapp, win, "已创建 1 个新任务")
        _assert_mixed_notice(msg, created_name="story.txt", skipped_name="dialog.rpy")
    finally:
        _close_window(qapp, win)


def test_mixed_batch_import_combines_created_and_deferred_notice(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        good = tmp_path / "notes.txt"
        good.write_text("Some notes.\n", encoding="utf-8")
        bad = tmp_path / "messages.po"
        bad.write_text('msgid "Hi"\nmsgstr ""\n', encoding="utf-8")
        win.import_paths([str(good), str(bad)], open_result=False)
        msg = _wait_for_notice_containing(qapp, win, "已创建 1 个新任务")
        _assert_mixed_notice(msg, created_name="notes.txt", skipped_name="messages.po")
    finally:
        _close_window(qapp, win)


def test_mixed_finder_open_combines_created_and_deferred_notice(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        good = tmp_path / "essay.txt"
        good.write_text("An essay paragraph.\n", encoding="utf-8")
        bad = tmp_path / "table.csv"
        bad.write_text("id,source,target\n1,Hello,\n", encoding="utf-8")
        win.open_external_files([str(good), str(bad)])
        msg = _wait_for_notice_containing(qapp, win, "已创建 1 个新任务")
        _assert_mixed_notice(msg, created_name="essay.txt", skipped_name="table.csv")
    finally:
        _close_window(qapp, win)


def test_mixed_import_notice_localized_in_all_7_languages():
    from folith.qt import i18n, import_completion

    prev = i18n.language()
    try:
        rendered = {}
        for lang in ("zh-CN", "en", "de", "es", "fr", "ru", "ar"):
            i18n.set_language(lang)
            text = import_completion.format_mixed_deferred_notice(
                created_count=1,
                created_names=["book.txt"],
                deferred_names=["strings.json"],
            )
            assert "book.txt" in text and "strings.json" in text and "1" in text, (lang, text)
            rendered[lang] = text
        for lang in ("en", "de", "es", "fr", "ru", "ar"):
            assert rendered[lang] != rendered["zh-CN"], lang
    finally:
        i18n.set_language(prev)
