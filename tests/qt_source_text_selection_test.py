"""工作台：任何一行的原文都能直接拖选、复制；点选和多选行的手感不变。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import core  # noqa: E402
from folith.qt import adapter, views  # noqa: E402

TEXTS = ["Alpha beta gamma delta epsilon.",
         "Second paragraph with several more words in it. " * 6,
         "Third paragraph closes the page."]


@pytest.fixture
def bench(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job = "select000000000001"
    state = core.new_job_state("a.docx")
    state.update(p1_done=True, paras=TEXTS,
                 pairs=[{"source": text, "target": "甲。"} for text in TEXTS])
    core.save_job_state(job, state)
    view = views.WorkbenchView()
    state = adapter.load_state(job)
    view.load(job, adapter.EngineConfig(target_lang="简体中文"), state,
              adapter.segment_rows(job, state), [])
    view.resize(1300, 800)
    view.show()
    for _ in range(20):
        app.processEvents()
        QTest.qWait(10)
    yield view, app
    view.close()


def _drag(view, app, row, column=1, *, down=0, modifiers=Qt.KeyboardModifier.NoModifier):
    viewport = view.segment_list.viewport()
    cell = view.segment_list.visualRect(view.segment_list.model().index(row, column))
    start = cell.topLeft() + QPoint(16, 18)
    target = viewport.childAt(start) or viewport

    def at(point):
        return target.mapFromGlobal(viewport.mapToGlobal(point))

    QTest.mousePress(target, Qt.MouseButton.LeftButton, modifiers, at(start))
    for step in range(1, 11):
        QTest.mouseMove(target, at(start + QPoint(12 * step, down * step // 10)))
        app.processEvents()
    end = start + QPoint(120, down)
    QTest.mouseRelease(target, Qt.MouseButton.LeftButton, modifiers, at(end))
    app.processEvents()


def test_one_drag_on_any_row_selects_its_source_text(bench):
    view, app = bench
    source = view.inline_editor.source_view
    for row in (2, 1, 0):          # 都不是当时的当前行（打开时是第 0 行）
        _drag(view, app, row)
        picked = source.textCursor().selectedText()
        assert view._active_position == row
        assert len(picked) > 5 and picked in TEXTS[row]
        assert TEXTS[row].startswith(picked[1:]) or picked in TEXTS[row][:40]
        assert view.selected_indexes() == [row]
        assert source.hasFocus()
        QApplication.clipboard().clear()
        QTest.keyClick(source, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        assert QApplication.clipboard().text() == picked


def test_dragging_past_the_row_keeps_one_row_and_extends_the_text(bench):
    view, app = bench
    _drag(view, app, 1, down=60)
    assert view.selected_indexes() == [1]
    assert len(view.inline_editor.source_view.textCursor().selectedText()) > 40


def test_a_click_selects_no_text_and_shift_click_still_picks_rows(bench):
    view, app = bench
    table = view.segment_list
    for row, modifiers in ((1, Qt.KeyboardModifier.NoModifier),
                           (2, Qt.KeyboardModifier.ShiftModifier)):
        point = table.visualRect(table.model().index(row, 1)).topLeft() + QPoint(16, 18)
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, modifiers, point)
        app.processEvents()
        assert not view.inline_editor.source_view.textCursor().hasSelection()
    assert view.selected_indexes() == [1, 2]


def test_the_pointer_says_the_source_is_text(bench):
    view, app = bench
    table = view.segment_list
    for column, shape in ((1, Qt.CursorShape.IBeamCursor), (0, Qt.CursorShape.ArrowCursor)):
        QTest.mouseMove(table.viewport(),
                        table.visualRect(table.model().index(2, column)).center())
        app.processEvents()
        assert table.viewport().cursor().shape() == shape


def test_selected_source_text_stands_out_from_the_current_row():
    """In the light theme the old colour equalled the row tint: selecting looked like nothing."""
    from folith.qt import style, theme, workbench_style

    for name in theme.theme_names():
        tokens = theme.tokens(name)
        colour = workbench_style.text_selection(tokens)
        assert colour.endswith(",.30)")
        assert f"selection-background-color: {colour}" in style.build_qss(name)
