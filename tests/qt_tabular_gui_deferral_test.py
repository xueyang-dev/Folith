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
    assert job_config.GUI_SOURCE_SUFFIXES == (
        ".pdf", ".docx", ".epub", ".txt", ".md", ".markdown",
        ".fb2", ".fb2.zip", ".kepub", ".html", ".htm")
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


_MINIMAL_XLF = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">\n'
    '  <file original="sample.txt" source-language="en" target-language="zh-CN" datatype="plaintext">\n'
    '    <body>\n'
    '      <trans-unit id="1"><source>Hello bilingual world.</source></trans-unit>\n'
    '    </body>\n'
    '  </file>\n'
    '</xliff>\n'
)


def test_mixed_tabular_plus_bilingual_shows_refusal_and_does_not_leak_to_next_txt(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        csv_file = tmp_path / "x.csv"
        csv_file.write_text("id,source,target\n1,Hello,\n", encoding="utf-8")
        xlf_file = tmp_path / "y.xlf"
        xlf_file.write_text(_MINIMAL_XLF, encoding="utf-8")
        txt_file = tmp_path / "z.txt"
        txt_file.write_text("Clean follow-up document.\n", encoding="utf-8")

        win.import_paths([str(csv_file), str(xlf_file)], open_result=False)
        msg1 = _wait_for_notice_containing(qapp, win, "已导入 1 个双语文件")
        assert "已导入 1 个双语文件" in msg1, msg1
        assert "。；" not in msg1, msg1
        assert "x.csv" in msg1, msg1
        assert job_config.GUI_DEFERRED_TABULAR_MESSAGE in msg1, msg1

        win.import_paths([str(txt_file)], open_result=False)
        msg2 = _wait_for_notice_containing(qapp, win, "z.txt")
        assert "已创建 1 个新任务" in msg2 and "z.txt" in msg2, msg2
        assert "x.csv" not in msg2, msg2
        assert job_config.GUI_DEFERRED_TABULAR_MESSAGE not in msg2, msg2
    finally:
        _close_window(qapp, win)


def test_mixed_tabular_plus_failing_doc_shows_refusal_and_does_not_leak_to_next_txt(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        csv_file = tmp_path / "x.csv"
        csv_file.write_text("id,source,target\n1,Hello,\n", encoding="utf-8")
        bad_doc = tmp_path / "empty_fail.txt"
        bad_doc.write_text("", encoding="utf-8")  # 0-byte file fails read_source_file
        txt_file = tmp_path / "z.txt"
        txt_file.write_text("Clean follow-up document.\n", encoding="utf-8")

        win.import_paths([str(csv_file), str(bad_doc)], open_result=False)
        msg1 = _wait_for_notice_containing(qapp, win, "empty_fail.txt")
        assert "empty_fail.txt" in msg1, msg1
        assert "x.csv" in msg1, msg1
        assert job_config.GUI_DEFERRED_TABULAR_MESSAGE in msg1, msg1

        win.import_paths([str(txt_file)], open_result=False)
        msg2 = _wait_for_notice_containing(qapp, win, "z.txt")
        assert "已创建 1 个新任务" in msg2 and "z.txt" in msg2, msg2
        assert "x.csv" not in msg2, msg2
        assert job_config.GUI_DEFERRED_TABULAR_MESSAGE not in msg2, msg2
    finally:
        _close_window(qapp, win)


def test_mixed_tabular_plus_doc_cancelled_shows_refusal_and_does_not_leak_to_next_txt(qapp, tmp_path, monkeypatch):
    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        csv_file = tmp_path / "cancel_me.csv"
        csv_file.write_text("id,source,target\n1,Hello,\n", encoding="utf-8")
        doc_file = tmp_path / "cancelled_doc.txt"
        doc_file.write_text("Will be cancelled.\n", encoding="utf-8")
        txt_file = tmp_path / "z.txt"
        txt_file.write_text("Clean follow-up document.\n", encoding="utf-8")

        real_import = adapter.import_documents

        def _cancelled_once(paths, *args, **kwargs):
            if any("cancelled_doc.txt" in str(p) for p in paths):
                return []
            return real_import(paths, *args, **kwargs)

        monkeypatch.setattr(adapter, "import_documents", _cancelled_once)
        win.import_paths([str(csv_file), str(doc_file)], open_result=False)
        msg1 = _wait_for_notice_containing(qapp, win, job_config.GUI_DEFERRED_TABULAR_MESSAGE)
        assert "cancel_me.csv" in msg1, msg1
        assert job_config.GUI_DEFERRED_TABULAR_MESSAGE in msg1, msg1

        win.import_paths([str(txt_file)], open_result=False)
        msg2 = _wait_for_notice_containing(qapp, win, "z.txt")
        assert "已创建 1 个新任务" in msg2 and "z.txt" in msg2, msg2
        assert "cancel_me.csv" not in msg2, msg2
        assert job_config.GUI_DEFERRED_TABULAR_MESSAGE not in msg2, msg2
    finally:
        _close_window(qapp, win)


def test_back_to_back_mixed_and_plain_imports_do_not_cross_contaminate(qapp, tmp_path, monkeypatch):
    from types import SimpleNamespace

    win, _data = _build_window(qapp, tmp_path, monkeypatch)
    try:
        csv_a = tmp_path / "first.csv"
        csv_a.write_text("id,source,target\n1,Hello,\n", encoding="utf-8")
        doc1 = tmp_path / "doc1.txt"
        doc1.write_text("First document.\n", encoding="utf-8")
        doc2 = tmp_path / "doc2.txt"
        doc2.write_text("Second document.\n", encoding="utf-8")

        submitted: list[dict] = []

        def _hold_submit(fn, *args, on_done=None, on_error=None, label="", **kwargs):
            submitted.append({
                "fn": fn,
                "args": args,
                "on_done": on_done,
                "on_error": on_error,
                "label": label,
            })

        notices: list[str] = []
        monkeypatch.setattr(win.runner, "submit", _hold_submit)
        monkeypatch.setattr(win, "_notice", lambda msg, **kw: notices.append(str(msg)))

        # Start two batches back-to-back before either completes
        win.import_paths([str(csv_a), str(doc1)], open_result=False)
        win.import_paths([str(doc2)], open_result=False)
        assert [c["label"] for c in submitted] == ["import", "import"]
        assert not getattr(win, "_pending_deferred_tabular_names", None)

        # Finish Batch 2 (plain doc2.txt) FIRST -> must NOT mention first.csv
        submitted[1]["on_done"]([
            SimpleNamespace(filename="doc2.txt", job_id="job-2", ok=True, created=True, error="")
        ])
        assert submitted[-1]["label"] == "home-list"
        submitted[-1]["on_done"](([], []))
        assert notices, "expected notice for doc2.txt"
        assert "doc2.txt" in notices[-1], notices[-1]
        assert "first.csv" not in notices[-1], notices[-1]
        assert job_config.GUI_DEFERRED_TABULAR_MESSAGE not in notices[-1], notices[-1]

        # Finish Batch 1 (first.csv + doc1.txt) SECOND -> MUST mention doc1.txt and first.csv
        submitted[0]["on_done"]([
            SimpleNamespace(filename="doc1.txt", job_id="job-1", ok=True, created=True, error="")
        ])
        assert submitted[-1]["label"] == "home-list"
        submitted[-1]["on_done"](([], []))
        assert "doc1.txt" in notices[-1], notices[-1]
        assert "first.csv" in notices[-1], notices[-1]
        assert job_config.GUI_DEFERRED_TABULAR_MESSAGE in notices[-1], notices[-1]
    finally:
        _close_window(qapp, win)
