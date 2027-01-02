"""工作台就地编辑：译文在中间的双语对照里改，右侧是作用于选中行的操作栏。

设计约定见 docs/agent-inspector-workspace.md："一个内容只能有一个可写位置"。
"""
from __future__ import annotations

import io
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QPlainTextEdit  # noqa: E402


def _docx(texts):
    from docx import Document

    buf = io.BytesIO()
    doc = Document()
    for text in texts:
        doc.add_paragraph(text)
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture()
def bench(tmp_path, monkeypatch):
    # This fixture exercises the CAT grid, even if the local preference opens Studio.
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    app = QApplication.instance() or QApplication([])
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    from folith.qt import adapter, views

    sources = ["First sentence of the book.",
               "A much longer second sentence that has to wrap across several lines "
               "when the row is expanded for editing in the middle of the grid.",
               "Third one."]
    path = tmp_path / "book.docx"
    path.write_bytes(_docx(sources))
    config = adapter.EngineConfig(target_lang="简体中文")
    job_id = adapter.import_documents([path], config)[0].job_id
    state = core.load_job_state(job_id)
    state["paras"] = sources
    state["pairs"] = [{"source": text, "target": f"译文{i}", "segment_uid": f"s{i}"}
                      for i, text in enumerate(sources)]
    state["p1_done"] = state["p2_done"] = True
    core.save_job_state(job_id, state)
    view = views.WorkbenchView()
    view.resize(1300, 800)
    view.show()
    view.load(job_id, config, adapter.load_state(job_id),
              adapter.segment_rows(job_id), [])
    app.processEvents()
    yield view, app
    view.flush_draft()
    view.hide()
    view.deleteLater()
    app.processEvents()


def _pump(app, seconds=0.2):
    deadline = time.time() + seconds
    while time.time() < deadline:
        app.processEvents()


def _apply_targets(view, targets):
    """Simulate one background refresh: replace the given translations in place.

    The row count does not change, which is exactly the path that used to skip
    the editor (#166): `_render_segments()` repaints the cells and the expanded
    row's target cell is covered by the inline editor.
    """
    import dataclasses

    rows = [dataclasses.replace(row, target=targets[row.index]) if row.index in targets else row
            for row in view._all_rows]
    view.apply(view.job_id, view._state, rows,
               getattr(view, "_last_runtime", {}), getattr(view, "_snapshots", []))


@pytest.mark.parametrize("focus_source", [False, True])
def test_scrolling_a_focused_editor_offscreen_preserves_selection(bench, focus_source):
    from folith.qt import adapter

    view, app = bench
    sources = [f"Paragraph {index} of the synthetic book." for index in range(120)]
    state = dict(view._state, paras=sources, pairs=[
        {"source": source, "target": f"第 {index} 段", "segment_uid": f"segment-{index}"}
        for index, source in enumerate(sources)
    ])
    view.apply(view.job_id, state, adapter.segment_rows(view.job_id, state), {}, [])
    view.select_segment(0)
    _pump(app)
    table = view.segment_list
    editor = view.inline_editor
    focus = editor.source_view if focus_source else view.target_edit
    focus.setFocus()
    app.processEvents()
    assert focus.hasFocus()

    scroll = table.verticalScrollBar()
    assert scroll.maximum() > table.viewport().height()
    scroll.setValue(scroll.maximum())
    app.processEvents()
    assert table.currentIndex().row() == view._active_position == 0
    assert editor.isHidden() and editor.source_view.isHidden()
    assert table.hasFocus()

    scroll.setValue(0)
    app.processEvents()
    assert editor.isVisible() and editor.source_view.isVisible()
    assert view.target_edit.toPlainText() == "第 0 段"


def test_the_only_editor_sits_in_the_selected_row_of_the_grid(bench):
    view, app = bench
    view.select_segment(1)
    _pump(app)
    editor = view.inline_editor
    # 编辑框是表格视口的子控件，摆在当前行的译文格里。
    assert editor.parentWidget() is view.segment_list.viewport()
    assert editor.isAncestorOf(view.target_edit)
    assert editor.isVisible()
    cell = view.segment_list.visualRect(view.segment_list.model().index(1, 2))
    assert cell.contains(editor.geometry().center())
    assert view.target_edit.toPlainText() == "译文1"
    # 展开行显示整段原文（不省略）并加高；其他行保持一行。
    assert view.segment_row_text(1, 1).endswith("middle of the grid.")
    assert view.segment_list.rowHeight(1) > view.segment_list.rowHeight(0)
    # 右侧没有原文 / 译文编辑框：一个内容只能有一个可写位置（批注框写的是批注，不是译文）。
    panel_editors = [widget for widget in view.inspector_scroll.findChildren(QPlainTextEdit)
                     if widget is not view.note_box.edit]
    assert panel_editors == []


def test_editor_follows_the_selection_and_collapses_the_previous_row(bench):
    view, app = bench
    # 用原文只有一行的那段：原文折成好几行时，行高由原文决定，保存条放得下就不用再变高
    # （Windows 的字体宽，第二段正是这样）。
    view.select_segment(0)
    _pump(app)
    resting = view.segment_list.rowHeight(0)
    assert resting >= view._natural_height(0)
    # 改了字，编辑框下面多出一条保存条，这一行一定更高；离开后收回到文字本身的高度。
    view.target_edit.setFocus()
    view.target_edit.insertPlainText("改")
    _pump(app)
    tall = view.segment_list.rowHeight(0)
    assert tall > resting
    view.select_segment(2)
    _pump(app)
    assert view.segment_list.rowHeight(0) == view._natural_height(0) < tall
    assert view.segment_row_text(0, 1) != ""
    cell = view.segment_list.visualRect(view.segment_list.model().index(2, 2))
    assert cell.contains(view.inline_editor.geometry().center())
    assert view.target_edit.toPlainText() == "译文2"


def test_rows_are_as_tall_as_their_longer_side_and_never_truncated(bench):
    """acceptance-feedback #20：每行整段显示，行高按原文 / 译文中较长的一方。"""
    from folith.qt import segment_editor

    view, app = bench
    view.select_segment(2)
    table = view.segment_list
    view.resize(700, 800)  # 两列随窗口伸缩：窗口变窄 → 列宽变化 → 去抖 → 分批重算
    _pump(app, 0.4)
    short, long_ = table.rowHeight(0), table.rowHeight(1)
    assert short >= segment_editor.ROW_HEIGHT
    assert long_ > short, "the wrapped source must make its row taller"
    assert view.segment_row_text(1, 1) == view._rows[1].source  # full text, no preview
    view.resize(2400, 800)
    _pump(app, 0.4)
    assert table.rowHeight(1) < long_, "a wider column needs fewer lines"


def test_save_bar_appears_only_after_a_change(bench):
    view, app = bench
    view.select_segment(0)
    _pump(app)
    footer = view.inline_editor.footer
    assert not footer.isVisibleTo(view.inline_editor)
    view.target_edit.setFocus()
    view.target_edit.insertPlainText("改")
    _pump(app)
    assert footer.isVisibleTo(view.inline_editor)
    assert view.inline_editor.state_label.text() == "● 未保存"
    assert view.submit_button.isVisibleTo(view.inline_editor)


def test_reverting_edit_to_committed_text_clears_dirty_and_writes_no_draft(bench):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    import core

    view, app = bench
    view.select_segment(0)
    _pump(app)
    edit = view.target_edit
    original = edit.toPlainText()
    edit.setFocus()
    edit.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(edit, Qt.Key.Key_X)
    _pump(app)
    assert view._dirty and view.inline_editor.footer.isVisibleTo(view.inline_editor)
    QTest.keyClick(edit, Qt.Key.Key_Backspace)
    _pump(app)
    assert edit.toPlainText() == original
    assert not view._dirty
    assert not view.inline_editor.footer.isVisibleTo(view.inline_editor)
    assert view.flush_draft()
    assert core.load_translation_drafts(view.job_id) == {}
    view.select_segment(1)
    _pump(app)
    assert core.load_translation_drafts(view.job_id) == {}


def test_reverting_after_autosave_clears_the_saved_draft(bench):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    from folith.qt import adapter
    import core

    view, app = bench
    view.select_segment(0)
    _pump(app)
    edit = view.target_edit
    original = edit.toPlainText()
    edit.setFocus()
    edit.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(edit, Qt.Key.Key_X)
    _pump(app)
    assert view.flush_draft()  # the 1.5 s autosave has persisted the edit
    assert core.load_translation_drafts(view.job_id)["s0"]["text"] == original + "x"
    rows = adapter.segment_rows(view.job_id)
    view.apply(view.job_id, view._state, rows,
               getattr(view, "_last_runtime", {}), getattr(view, "_snapshots", []))
    _pump(app)
    assert view._rows[0].has_draft
    assert view.inline_editor.footer.isVisibleTo(view.inline_editor)
    QTest.keyClick(edit, Qt.Key.Key_Backspace)
    _pump(app)
    assert edit.toPlainText() == original
    assert not view._dirty
    assert core.load_translation_drafts(view.job_id) == {}
    assert not view._rows[0].has_draft
    assert not view.inline_editor.footer.isVisibleTo(view.inline_editor)
    view.select_segment(1)
    _pump(app)
    view.select_segment(0)
    _pump(app)
    assert view.target_edit.toPlainText() == original


def test_translation_arriving_in_the_open_row_shows_up_without_reselecting(bench):
    """#166：停在当前段不动时，后台返回的译文要自己出现，而不是等用户换行。"""
    view, app = bench
    view.select_segment(0)
    _pump(app)
    assert view.target_edit.toPlainText() == "译文0"

    _apply_targets(view, {0: "后台刚译好的一句"})
    _pump(app)

    assert view.target_edit.toPlainText() == "后台刚译好的一句"
    # The cell under the overlay must agree: otherwise the grid flashes the old
    # text as soon as the overlay moves to another row.
    assert view.segment_row_text(0, 2) == "后台刚译好的一句"


def test_translation_arriving_does_not_overwrite_uncommitted_typing(bench):
    """Never trade a lost keystroke for a fresher translation."""
    view, app = bench
    view.select_segment(0)
    _pump(app)
    view.target_edit.setFocus()
    view.target_edit.insertPlainText("我正在改")
    _pump(app)
    assert view._dirty

    _apply_targets(view, {0: "后台新译文"})
    _pump(app)

    assert view.target_edit.toPlainText() == "我正在改译文0"
    assert view._dirty


def test_saved_draft_survives_a_translation_that_arrives(bench):
    """`flush_draft()` clears `_dirty`; the text is still the user's, not the job's."""
    view, app = bench
    view.select_segment(0)
    _pump(app)
    view.target_edit.setFocus()
    view.target_edit.insertPlainText("我的草稿")
    _pump(app)
    assert view.flush_draft()
    assert not view._dirty

    _apply_targets(view, {0: "后台新译文"})
    _pump(app)

    assert view.target_edit.toPlainText() == "我的草稿译文0"


def test_clearing_the_editor_is_not_undone_by_the_next_refresh(bench):
    """A cleared editor is a user edit; the refresh must not type the old text back.

    `_text_changed()` lays the overlay out *before* it sets `_dirty`, so a
    `_dirty`-only guard arrives one refresh too late. Caught by the IME
    structural pre-check in `tests/qt_client_window_test.py`.
    """
    view, app = bench
    view.select_segment(0)
    _pump(app)
    view.target_edit.setPlainText("")      # what select-all + delete does
    _apply_targets(view, {0: "译文0"})
    _pump(app)
    assert view.target_edit.toPlainText() == ""


def test_longer_translation_that_arrives_grows_the_open_row(bench):
    """The overlay is synced before the row height is measured, or text gets clipped."""
    view, app = bench
    # 把译文列压窄：行高是否随文字增长取决于真的换行了几行。宽列 + 缺中文字形的
    # 环境里，这段文字可能只排一两行，天然高度在"展开行最小高度"以下，就没有
    # 可增长的余地（CI 上 60 > 60）。压窄列宽让所有平台都真的换行。
    view.segment_list.setColumnWidth(2, 320)
    view.select_segment(0)
    _pump(app)
    before = view.segment_list.rowHeight(0)
    # 24 次（约 310 字）：译文列在 CI 上会被拉伸到很宽，次数少时只排一两行，天然
    # 高度仍在"展开行最小高度"（60）以下，行高没有可增长的余地。取足够长，让任何
    # 列宽下都至少排三行。
    longer = "后台返回了一段明显更长的译文，" * 24

    _apply_targets(view, {0: longer})
    _pump(app)

    assert view.target_edit.toPlainText() == longer
    assert view.segment_list.rowHeight(0) > before


def test_multiline_first_translation_opens_at_the_top(bench):
    from folith.qt import adapter

    view, app = bench
    view.resize(900, 520)
    view.segment_list.setColumnWidth(2, 260)
    state = dict(view._state, pairs=[
        {**pair, "target": ""} for pair in view._state["pairs"]])
    rows = adapter.segment_rows(view.job_id, state)
    view.apply(view.job_id, state, rows, {}, [])
    view.select_segment(0)
    _pump(app)
    edit = view.target_edit
    assert edit.toPlainText() == ""

    russian = ("Это длинный русский перевод первой строки, "
               "который занимает несколько строк в редакторе. ") * 12
    _apply_targets(view, {0: russian})
    _pump(app)
    assert edit.toPlainText() == russian
    bar = edit.verticalScrollBar()
    assert bar.maximum() > 0, "fixture must overflow the editor"
    assert bar.value() == 0, "the first line must stay visible when the translation arrives"

    # Switching to another long paragraph also opens at its top, not at the old scroll.
    other = "Другая длинная строка перевода. " * 30
    state = dict(view._state, pairs=[
        {**pair, "target": other if index == 1 else pair["target"]}
        for index, pair in enumerate(view._state["pairs"])])
    view.apply(view.job_id, state, adapter.segment_rows(view.job_id, state), {}, [])
    view.select_segment(1)
    _pump(app)
    assert view.target_edit.toPlainText() == other
    assert view.target_edit.verticalScrollBar().maximum() > 0
    assert view.target_edit.verticalScrollBar().value() == 0


def test_ctrl_return_in_the_editor_saves_and_moves_on(bench):
    from PySide6.QtTest import QTest

    view, app = bench
    submitted: list[int] = []
    view.editSubmitted.connect(submitted.append)
    view.select_segment(0)
    _pump(app)
    view.target_edit.setFocus()
    view.target_edit.insertPlainText("改")
    QTest.keyClick(view.target_edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    _pump(app)
    assert submitted and submitted[0] == 0
    assert view.current_index() == 1
    # 没改过时 ⌘↩ 只是下一段，不提交。
    submitted.clear()
    QTest.keyClick(view.target_edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    _pump(app)
    assert submitted == []
    assert view.current_index() == 2


def test_operation_panel_acts_on_the_selection(bench):
    view, app = bench
    view.select_segment(1)
    _pump(app)
    assert view.selection_title.text() == "第 2 段"
    assert view.retranslate_button.isVisibleTo(view)
    assert not view.review_selected_button.isVisibleTo(view)
    view.select_segments([0, 1, 2])
    _pump(app)
    assert view.selection_title.text() == "已选 3 段"
    assert view.review_selected_button.isVisibleTo(view)
    assert "3" in view.review_selected_button.text()
    assert not view.retranslate_button.isVisibleTo(view)
    assert not view.single_segment_section.isVisibleTo(view)


def test_filter_menu_combines_conditions(bench):
    view, app = bench
    from folith.qt import adapter

    state = dict(view._state)
    pairs = [dict(pair) for pair in state.get("pairs") or []]
    pairs[0]["from_tm"] = True
    pairs[2]["from_tm"] = True
    state["pairs"] = pairs
    state["findings"] = [{"segment_index": 2, "category": "terminology_consistency",
                          "severity": "actionable", "reason": "术语", "resolved": False}]
    state["source_quality_gate"] = {"flags": [{"segment_index": 0}]}
    view._state = state
    assert adapter.term_issue_indexes(state) == {2}
    assert adapter.source_quality_indexes(state) == {0}

    view.filter_actions["tm"].setChecked(True)
    assert view.filtered_indexes() == [0, 2]
    assert view.filter_button.text() == "筛选 · 1"
    assert view.filter_button.property("active") == "true"  # highlighted while filtered
    view.filter_actions["term_issues"].setChecked(True)
    assert view.filtered_indexes() == [2]
    view.clear_filters()
    assert view.filtered_indexes() == [0, 1, 2]
    assert view.filter_button.text() == "全部段落"
    assert view.filter_button.property("active") == "false"


def test_save_and_next_skips_confirmed_segments(bench):
    view, app = bench
    rows = list(view._all_rows)
    import dataclasses

    # 打开任务时的交付门禁对账会把这几段合成的短译文记成确定性发现项
    # （segments 0-2 的译文只有三个字）。这个用例只验证「已审校的行会被跳过」
    # 这条行状态规则，先清掉门禁发现项，别让另一条规则决定结果。
    view._state["findings"] = []
    view._all_rows = [dataclasses.replace(rows[0], status="待审校"),
                      dataclasses.replace(rows[1], status="已审校", reviewed=True),
                      dataclasses.replace(rows[2], status="待审校")]
    view._render_segments()
    view.select_segment(0)
    _pump(app)
    target = view._next_unconfirmed_position()
    assert view._rows[target].index == 2


def test_bulk_draft_helpers(bench):
    view, app = bench
    from folith.qt import adapter

    job = view.job_id
    state = adapter.load_state(job)
    uid0 = adapter.core.segment_uid(state["pairs"][0])
    uid1 = adapter.core.segment_uid(state["pairs"][1])
    adapter.save_draft(job, uid0, "新译文0", "译文0")
    adapter.save_draft(job, uid1, "新译文1", "更早的译文")   # 基于旧译文
    view._all_rows = adapter.segment_rows(job)
    view._render_segments()
    assert not view.drafts_banner.isHidden()
    assert "2 段" in view.drafts_label.text()
    result = adapter.submit_all_drafts(job)
    assert result["saved"] == 1 and result["stale"] == [1]
    assert adapter.load_state(job)["pairs"][0]["target"] == "新译文0"
    assert adapter.discard_all_drafts(job) == 1
    assert adapter.pending_draft_count(job) == 0


def test_word_count_bar_and_dialog(bench):
    view, app = bench
    view.select_segment(0)
    _pump(app)
    assert not view.word_bar.isHidden()
    total = view.word_total_label.text()
    assert total.startswith("原文 ") and "已译 100%" in total
    assert view.word_selection_label.text().startswith("第 1 段：原文 5 词")
    view.select_segments([0, 1])
    _pump(app)
    assert view.word_selection_label.text().startswith("所选 2 段")
    from folith.qt.dialogs import WordCountDialog

    dialog = WordCountDialog(view._word_count, view._all_rows[:2], view)
    assert dialog.table.item(0, 0).text().startswith("全部")
    assert dialog.selection_label is not None


def test_appending_segments_preserves_existing_model_indexes(bench):
    view, app = bench
    import dataclasses

    from PySide6.QtCore import QPersistentModelIndex

    existing = QPersistentModelIndex(view.segment_list.model().index(0, 1))
    rows = list(view._all_rows)
    rows.append(dataclasses.replace(rows[-1], index=len(rows), segment_uid="s-extra",
                                    source="Appended sentence.", target="追加译文"))
    view._state.setdefault("pairs", []).append(
        {"source": "Appended sentence.", "target": "追加译文", "segment_uid": "s-extra"})
    view._reset_all_rows(rows)
    view._render_segments()
    app.processEvents()
    assert view.segment_list.model().rowCount() == 4
    assert existing.isValid() and existing.data() == "First sentence of the book."
    assert view.segment_row_text(3, 1) == "Appended sentence."
    assert view.segment_row_text(3, 2) == "追加译文"


def test_changed_prefix_rebuilds_rows_instead_of_reusing_stale_cells(bench):
    view, app = bench
    import dataclasses

    rows = list(view._all_rows)
    rows[0] = dataclasses.replace(rows[0], segment_uid="s-changed",
                                  source="Changed source.", target="Changed target")
    rows.append(dataclasses.replace(rows[-1], index=len(rows), segment_uid="s-extra",
                                    source="Appended sentence.", target="追加译文"))
    view._state.setdefault("pairs", []).append(
        {"source": "Appended sentence.", "target": "追加译文", "segment_uid": "s-extra"})
    view._reset_all_rows(rows)
    view._render_segments()
    app.processEvents()
    assert view.segment_list.model().rowCount() == 4
    assert view.segment_row_text(0, 1) == "Changed source."
    assert view.segment_row_text(0, 2) == "Changed target"


def test_replacing_a_large_grid_publishes_rows_without_cell_notifications(bench, monkeypatch):
    import dataclasses

    view, app = bench
    model = view.segment_list.model()
    changes, resets = [], []
    model.dataChanged.connect(lambda *_: changes.append(1))
    model.modelReset.connect(lambda: resets.append(1))
    base = view._visible_rows()
    rows = [dataclasses.replace(base[i % len(base)], index=i, segment_uid=f"new-{i}")
            for i in range(1200)]
    view._reset_all_rows(rows)
    monkeypatch.setattr(view, "_visible_rows", lambda: rows)
    view._render_segments()
    app.processEvents()
    assert model.rowCount() == 1200
    assert view.segment_row_text(1199, 2) == rows[1199].target
    assert len(resets) == 1
    assert changes == []


# ---- 撤销：键盘输入走 Qt 原生栈；整段程序化替换（AX/辅助功能）走本地快照 ----------
def _press_undo(edit, *, shift=False):
    from PySide6.QtTest import QTest

    modifiers = Qt.KeyboardModifier.ControlModifier
    if shift:
        modifiers |= Qt.KeyboardModifier.ShiftModifier
    QTest.keyClick(edit, Qt.Key.Key_Z, modifiers)


def test_cmd_z_undoes_typed_text(bench):
    view, app = bench
    view.select_segment(0)
    _pump(app)
    edit = view.target_edit
    edit.setFocus()
    edit.insertPlainText("改")
    _pump(app)
    assert edit.toPlainText() == "改译文0"
    _press_undo(edit)
    _pump(app)
    assert edit.toPlainText() == "译文0"


def test_cmd_z_undoes_a_programmatic_value_replacement(bench):
    """AX/assistive clients may replace the whole value without a keystroke.

    Qt does not put that on its undo stack, so before this fix ⌘Z did nothing and
    the acceptance run kept seeing ``x[2]`` after pressing ⌘Z. The editor keeps a
    small text history for exactly that path, while typed changes still use Qt's
    native undo.
    """
    view, app = bench
    view.select_segment(0)
    _pump(app)
    edit = view.target_edit
    assert edit.toPlainText() == "译文0"
    # Explicit base-class call = the same non-undoable whole-value replacement a
    # native accessibility client performs (our Python override is bypassed).
    QPlainTextEdit.setPlainText(edit, "x译文0")
    _pump(app)
    assert edit.toPlainText() == "x译文0"
    assert not edit.document().isUndoAvailable()
    _press_undo(edit)
    _pump(app)
    assert edit.toPlainText() == "译文0"


def test_programmatic_undo_can_be_redone(bench):
    view, app = bench
    view.select_segment(0)
    _pump(app)
    edit = view.target_edit
    QPlainTextEdit.setPlainText(edit, "x译文0")
    _pump(app)
    _press_undo(edit)
    _pump(app)
    assert edit.toPlainText() == "译文0"
    _press_undo(edit, shift=True)
    _pump(app)
    assert edit.toPlainText() == "x译文0"


def test_loading_another_segment_starts_a_fresh_undo_history(bench):
    view, app = bench
    view.select_segment(0)
    _pump(app)
    edit = view.target_edit
    QPlainTextEdit.setPlainText(edit, "x译文0")
    _pump(app)
    view.select_segment(2)
    _pump(app)
    assert edit.toPlainText() == "译文2"
    _press_undo(edit)
    _pump(app)
    # Nothing from segment 0 may come back after moving to segment 2.
    assert edit.toPlainText() == "译文2"


def test_selection_uses_indexes_and_only_dispatches_once(bench, monkeypatch):
    from folith.qt import adapter

    view, _ = bench
    seen = []
    load_row = view._load_selected_row

    def load(position):
        seen.append(position)
        load_row(position)

    class IndexedOnly(list):
        def __iter__(self):
            raise AssertionError("selection walked the document")

    def unexpected(*_args, **_kwargs):
        raise AssertionError("selection rebuilt the full segment projection")

    monkeypatch.setattr(view, "_load_selected_row", load)
    monkeypatch.setattr(view, "_all_rows", IndexedOnly(view._all_rows))
    monkeypatch.setattr(view, "_rows", IndexedOnly(view._rows))
    for name in ("excluded_segments", "findings", "review_queue", "segment_glossary"):
        monkeypatch.setattr(adapter, name, unexpected)

    assert view.select_segment(1)
    view._row_selected(1)  # render restore or a repeated Qt notification
    assert view.select_segment(1)
    assert view.select_segment(2)
    assert view.select_segment(1)
    assert seen == [1, 2, 1]
    assert view.current_index() == 1
    assert view.target_edit.toPlainText() == "译文1"



def test_virtual_grid_exposes_table_and_cell_text_to_qt_accessibility(bench):
    from PySide6.QtGui import QAccessible

    view, _ = bench
    accessible = QAccessible.queryAccessibleInterface(view.segment_list)
    assert accessible.role() == QAccessible.Role.Table
    names = {accessible.child(i).text(QAccessible.Text.Name)
             for i in range(accessible.childCount())}
    assert {"Third one.", "译文2"} <= names
