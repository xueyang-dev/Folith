"""P4 validation slice: interrupted drawers, stable rows and preferences."""
from __future__ import annotations

import os
import time

import pytest

# Animations and Qt.Popup activation are timing-sensitive on the real
# Cocoa platform; like the other Qt test files, run deterministically.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView, QWidget

from folith.qt import adapter, frame_clock, motion, platform_motion, style, views


def _wait_for(predicate, timeout_ms=1500):
    deadline = time.monotonic() + timeout_ms / 1000
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    return bool(predicate())


@pytest.fixture()
def app():
    return QApplication.instance() or QApplication([])


def _settle_row_heights(view, timeout_ms=8000):
    """Wait until the incremental row-height pass and its debounce are idle."""
    return _wait_for(
        lambda: not (view._heights_pending or view._height_timer.isActive()
                     or view._height_resize.isActive()),
        timeout_ms=timeout_ms)


def _assert_row_pinned(view, row, expected_y, label, timeout_ms=8000):
    """Assert one row's viewport y survives the whole rewrap pass.

    The pass is asynchronous (120 ms debounce, then 200-row batches), so one
    assertion after a fixed sleep both races the pass and cannot see a
    transient jump.  Check the invariant every round, and fail if the pass
    never drains instead of sleeping through it.
    """
    table = view.segment_list
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        y = table.rowViewportPosition(row)
        assert abs(y - expected_y) <= 1, (
            f"{label}: row {row} moved from {expected_y} to {y} during the rewrap")
        idle = not (view._heights_pending or view._height_timer.isActive()
                    or view._height_resize.isActive())
        if idle:
            return
        assert time.monotonic() < deadline, f"{label}: the rewrap did not settle"
        QTest.qWait(10)


def test_reduce_motion_priority_and_system_fallback(monkeypatch):
    monkeypatch.setattr(motion, "_system_reduce_motion", lambda: True)
    monkeypatch.delenv("FOLITH_REDUCE_MOTION", raising=False)
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.delenv("FOLITH_QT_NONINTERACTIVE", raising=False)
    assert motion.reduced()
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    assert not motion.reduced()
    monkeypatch.delenv("FOLITH_REDUCE_MOTION")
    monkeypatch.setattr(motion, "_system_reduce_motion", lambda: False)
    assert not motion.reduced()
    monkeypatch.setenv("FOLITH_QT_NONINTERACTIVE", "1")
    assert motion.reduced()


def test_reduce_motion_never_reads_stored_settings(monkeypatch):
    """没有界面能写的偏好不能参与判断：测试和脚本不能依赖开发者本机的 QSettings。"""
    assert not hasattr(motion, "QSettings")


def test_reduced_asks_the_platform_boundary_and_caches_it(monkeypatch):
    calls = []
    monkeypatch.setattr(
        platform_motion, "system_reduce_motion", lambda: calls.append("read") or True)
    monkeypatch.delenv("FOLITH_REDUCE_MOTION", raising=False)
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.delenv("FOLITH_QT_NONINTERACTIVE", raising=False)
    motion._cache.update(at=0.0, value=False)
    assert motion.reduced() is True
    assert motion.reduced() is True
    assert calls == ["read"]


def test_reduced_transparency_uses_the_platform_boundary(monkeypatch):
    calls = []
    monkeypatch.setattr(
        platform_motion, "system_reduce_transparency",
        lambda: calls.append("read") or True)
    monkeypatch.delenv("FOLITH_REDUCE_TRANSPARENCY", raising=False)
    monkeypatch.setattr(motion.sys, "platform", "darwin")
    motion._transparency_cache.update(at=0.0, value=False)
    assert motion.reduced_transparency() is True
    assert calls == ["read"]


def test_animation_is_interruptible_and_latest_completion_wins(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    owner = QWidget()
    controller = motion.Motion(owner)
    values, completions = [], []
    controller.animate("panel", 0, 1, values.append,
                       finished=lambda: completions.append("old"))
    frame_clock.clock().beat(.08)
    assert 0 < values[-1] < 1
    for i in range(20):
        controller.animate("panel", values[-1], float(i % 2), values.append,
                           finished=lambda: completions.append("latest"))
    # Redirected from where it was, not queued and not snapped to an end.
    assert controller.running("panel") and 0 < values[-1] < 1
    assert _wait_for(lambda: not controller.running("panel"), 3000)
    assert values[-1] == 1 and completions == ["latest"]
    owner.deleteLater()


def test_reduced_transition_has_no_intermediate_frames(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    owner = QWidget()
    controller = motion.Motion(owner)
    values = []
    controller.animate("panel", 0, 1, values.append)
    assert values == [1] and not controller.running("panel")
    owner.deleteLater()


@pytest.fixture()
def bench(app, tmp_path, monkeypatch):
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("motion.docx")
    sources = [("A long paragraph that must remain fully visible. " * (1 + i % 7))
               for i in range(120)]
    state.update(paras=sources, p1_done=True, p2_done=True,
                 pairs=[{"source": text, "target": "译文。" * (1 + i % 3),
                         "segment_uid": f"s{i}"} for i, text in enumerate(sources)])
    core.save_job_state("motionjob", state)
    view = views.WorkbenchView()
    view.resize(1440, 900)
    view.show()
    view.load("motionjob", adapter.EngineConfig(), adapter.load_state("motionjob"),
              adapter.segment_rows("motionjob"), [])
    QTest.qWait(100)
    yield view
    view.hide()
    view.deleteLater()
    app.processEvents()


def test_visible_target_row_keeps_its_position_even_with_reduced_motion(bench, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    table = bench.segment_list
    bench.select_segment(10)
    table.verticalScrollBar().setValue(table.rowViewportPosition(10) - 100
                                      + table.verticalScrollBar().value())
    for position in range(11, 16):
        # Row heights vary with native fonts. Arrange each target fully inside
        # the viewport before checking that selection preserves its position.
        table.verticalScrollBar().setValue(
            table.verticalScrollBar().value() + table.rowViewportPosition(position) - 100)
        before = table.rowViewportPosition(position)
        assert 0 <= before < table.viewport().height()
        bench.select_segment(position)
        assert abs(table.rowViewportPosition(position) - before) <= 2
        assert bench.inline_editor.isVisible()


def test_opening_drawer_reuses_current_state_and_refreshes_new_state(bench, monkeypatch):
    calls = []
    original = adapter.followup_view

    def counted(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(adapter, "followup_view", counted)
    for _ in range(3):
        bench.set_followup_drawer_open(True)
        bench.set_followup_drawer_open(False)
    assert not calls
    # Swapping the state object must go through _replace_state(): the domain
    # cache is invalidated there, which is what makes the refresh visible.
    # Assigning _state directly used to work only via a property setter that
    # bumped every domain unconditionally; that setter was removed in #344.
    bench._replace_state(dict(bench._state))
    bench._render_followup()
    assert len(calls) == 1


def test_changing_reference_content_does_not_move_the_actions(bench, app):
    bench.select_segment(10)
    QTest.qWait(50)
    buttons = (bench.copy_source_button, bench.review_button, bench.analyze_button)
    before = [button.mapTo(bench, button.rect().topLeft()).y() for button in buttons]
    hint = bench.inspector_scroll.widget().sizeHint().height()
    bench.attention_label.show()
    bench.attention_list.show()
    bench.attention_list.set_items(
        [{"summary": "A substantial review finding. " * 10, "severity": "actionable"}], [])
    bench.term_list.set_terms([{"source": f"Source {i}", "target": f"Target {i}"}
                               for i in range(20)])
    app.processEvents()
    assert [button.mapTo(bench, button.rect().topLeft()).y() for button in buttons] == before
    assert bench.inspector_scroll.widget().sizeHint().height() == hint
    QTest.qWait(50)  # nested scroll-area geometry settles through queued layout requests
    assert bench.segment_extra_section.verticalScrollBar().maximum() > 0
    bench.segment_extra_section.setFocus()
    bench.segment_extra_section.verticalScrollBar().setValue(0)
    QTest.keyClick(bench.segment_extra_section, Qt.Key.Key_PageDown)
    assert bench.segment_extra_section.verticalScrollBar().value() > 0


def test_reference_area_fills_the_inspector_height(bench, app):
    """参考区随窗口高度伸缩（不是固定 360 px）：窗口变高，它跟着变高。"""
    bench.select_segment(10)
    bench.resize(1400, 760)
    QTest.qWait(50)
    short = bench.segment_extra_section.height()
    bench.resize(1400, 1100)
    QTest.qWait(50)
    assert bench.segment_extra_section.height() > short + 200


def test_reference_overflow_scrolls_without_compressing_term_rows(bench, app):
    bench.term_list.set_terms([{"source": "A name", "target": "译名"},
                               {"source": "Another name", "target": "另一个译名"}])
    bench.note_box.setMinimumHeight(700)   # 前后文平时隐藏（只在筛选时出现），用批注撑出溢出
    # Nested scroll-area layout is queued and can take longer on a busy CI runner.
    assert _wait_for(lambda: bench.segment_extra_section.verticalScrollBar().maximum() > 0)
    for button in bench.term_list.buttons:
        assert button.height() >= button.sizeHint().height()


def test_drawer_restores_the_inspector_width_chosen_by_the_user(bench, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    split = bench.translation_split
    sizes = split.sizes()
    side = split.indexOf(bench.right_panel)
    grid = split.indexOf(bench.grid_card)
    sizes[grid] -= 70
    sizes[side] += 70
    split.setSizes(sizes)
    before = split.sizes()[side]
    bench.set_followup_drawer_open(True)
    bench.set_followup_drawer_open(False)
    assert abs(split.sizes()[side] - before) <= 1


def test_reference_scroll_area_is_readable_in_dark_theme(bench, app):
    previous = style.current_theme()
    try:
        style.apply_theme(app, "dark")
        app.processEvents()
        background = bench.segment_extra_section.viewport().grab().toImage().pixelColor(1, 1)
        assert background.lightness() < 100
    finally:
        style.apply_theme(app, previous)


def test_drawer_styles_use_valid_tokens_in_every_theme():
    for name in ("light", "dark"):
        assert "QFrame#followupDrawer" in style.build_qss(name)


def test_probe_poll_interval_does_not_block_gui_heartbeat(app, tmp_path):
    from PySide6.QtCore import QTimer
    from folith.qt.selftest import Flow

    ticks = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    try:
        flow = Flow(None, app, out_dir=tmp_path)
        assert not flow.pump(.3, lambda: False, interval=.5)
        assert len(ticks) >= 4
    finally:
        timer.stop()


def test_progress_never_runs_ahead_and_stage_reset_is_immediate(app, monkeypatch):
    from folith.qt.components import ProgressTrack

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    track = ProgressTrack()
    track.set_stage("translation")
    track.setValue(20)
    track.setValue(70)
    frame_clock.clock().beat(.03)
    shown = track._display_value
    assert 20 < shown < track.value() == 70
    track.setValue(75)  # a rapid update redirects the bar, it never queues or jumps
    assert shown <= track._display_value < 75
    assert _wait_for(lambda: track._display_value == 75, 3000)
    track.set_stage("review")
    track.setValue(5)
    assert track._display_value == track.value() == 5
    assert not track._motion.running("value")
    track.deleteLater()


def test_view_effect_renders_and_releases_without_moving_input_geometry(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    widget = QWidget()
    widget.resize(240, 100)
    widget.show()
    geometry = widget.geometry()
    controller = motion.Motion(widget)
    controller.reveal("view", widget)
    QTest.qWait(80)
    assert not widget.grab().isNull()
    assert widget.geometry() == geometry
    assert _wait_for(lambda: widget.graphicsEffect() is None), (
        "a finished reveal leaves no effect installed")
    controller.nod("tone", widget)
    QTest.qWait(70)
    assert not widget.grab().isNull()
    assert _wait_for(lambda: widget.graphicsEffect() is None)
    widget.close()
    widget.deleteLater()


def test_popover_interruptions_and_native_escape(app, monkeypatch):
    from PySide6.QtWidgets import QLabel, QPushButton
    from folith.qt.components import Popover

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    anchor = QPushButton("anchor")
    anchor.show()
    popup = Popover("Details", QLabel("content"), anchor)
    closed = []
    popup.closed.connect(lambda: closed.append(True))
    popup.open_at(anchor)
    assert popup._motion.running("popup")
    # Final size and content from the first frame; the entrance only uncovers it.
    assert popup.isVisible() and popup.body.isVisible()
    assert popup.size() == popup._popup_size
    popup.close()  # closed is closed: input is back at once, a picture fades out
    assert not popup.isVisible() and len(closed) == 1
    QTest.qWait(30)
    popup.open_at(anchor)
    assert _wait_for(lambda: not popup._motion.running("popup"), 3000)
    assert popup.isVisible() and popup.windowOpacity() == 1.0 and len(closed) == 1
    QTest.keyClick(popup, Qt.Key.Key_Escape)
    assert not popup.isVisible() and len(closed) == 2
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    popup.open_at(anchor)
    assert popup.body.isVisible() and not popup._motion.running("popup")
    popup.close()
    assert not popup.isVisible()
    anchor.close()
    anchor.deleteLater()


def test_save_acknowledgement_waits_for_persistence(bench, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    index = bench._rows[0].index
    bench.show_saved_locally(index, "saved text")
    def said():
        return bench._segment_model.index(0, 0).data(Qt.ItemDataRole.AccessibleDescriptionRole)

    assert "正在保存…" in said()
    bench.settle_saved(index)
    bench.confirm_saved(index)
    assert "正在保存…" not in said() and "人工修改" in said()
    assert index in bench.row_delegate.saved
    assert _wait_for(lambda: index not in bench.row_delegate.saved)


def test_inline_activity_restores_buttons_and_cancels_delayed_progress(app, monkeypatch):
    from PySide6.QtWidgets import QPushButton
    from folith.qt.components import ButtonActivity

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    owner = QWidget()
    button = QPushButton("Import", owner)
    button.setAccessibleDescription("Choose a file")
    activity = ButtonActivity([button], "Importing…", owner)
    dialogs = []
    activity.show_progress_after(50, lambda: dialogs.append(True))
    assert not button.isEnabled() and button.text() == "Importing…"
    angle = activity._angle
    QTest.qWait(40)
    assert activity._angle == angle
    activity.close()
    QTest.qWait(60)
    assert not dialogs and button.isEnabled() and button.text() == "Import"
    assert button.accessibleDescription() == "Choose a file"
    owner.deleteLater()


def test_reopening_same_sized_grid_restores_editor_and_inspector(bench):
    bench.select_segment(5)
    job_id = bench.job_id
    bench.load(job_id, adapter.EngineConfig(), adapter.load_state(job_id),
               adapter.segment_rows(job_id), [])
    assert bench.current_index() == 5
    assert bench._loaded_uid == bench._rows[5].segment_uid
    assert bench.target_edit.toPlainText() == bench._rows[5].target
    assert bench.inline_editor.isVisibleTo(bench)


def test_source_location_waits_for_transition_and_follows_latest_selection(bench, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    bench._pdf_ok = True
    bench._source_available = True
    located = []
    monkeypatch.setattr(bench.pdf_panel, "locate", lambda index, **kw: located.append(index))
    bench.set_source_open(True)
    assert bench.pdf_panel._render_deferred and not located
    bench.select_segment(4)
    assert not located
    # The reveal is driven by the animation clock.  A fixed 350 ms is enough on
    # a developer machine but not on a loaded CI runner; wait for the transition
    # to finish while still asserting it did not happen synchronously.
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and (
            located != [4] or bench.pdf_panel._render_deferred):
        QTest.qWait(50)
    assert located == [4] and not bench.pdf_panel._render_deferred
    assert not bench._motion.running("translation-columns")


def test_column_rewrap_keeps_visible_editor_anchored(bench, monkeypatch):
    """A real column rewrap keeps what the reader is looking at in place.

    Columns 1/2 are ``Stretch`` sections, so ``setColumnWidth`` is undone
    inside the same call and this test used to drive no rewrap at all
    (``sectionResized`` reported 474 -> 474).  Drive the user's real path
    instead: toggling the source panel runs ``_transition_columns``, the
    splitter resizes the grid, and the Stretch sections re-wrap the rows
    through ``sectionResized`` -> the 120 ms debounce -> the row-height pass.

    With the active row on screen, it is the anchor (the hybrid rule: the
    visible active row, else the first visible row), so its viewport y must
    not move -- the inline editor lives on that row.  Scrolling away is
    covered too: the same real transition must then pin the first visible
    row.  Before P0-3 the correction was skipped whenever the active row was
    off screen, and the whole screen moved by the summed height delta of the
    rows above it.
    """
    # Under offscreen runs motion is already reduced, but the test must not
    # depend on the developer's macOS setting: the transition has to finish
    # synchronously so the assertions below can watch the debounced pass from
    # its first millisecond.  The signal chain under test is unchanged.
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    table = bench.segment_list
    bench._source_available = True       # the left panel needs a source to open
    bench.select_segment(40)
    QTest.qWait(30)

    bar = table.verticalScrollBar()
    bar.setValue(bar.value() + table.rowViewportPosition(40) - 180)
    assert _settle_row_heights(bench)
    assert 0 <= table.rowViewportPosition(40) < table.viewport().height()

    # ---- the visible active row: the original assertion of this test -----
    anchored = table.rowViewportPosition(40)
    width_before = table.columnWidth(1)
    height_before = sum(table.rowHeight(position) for position in range(40))
    bench.set_source_open(True)
    assert table.columnWidth(1) < width_before, (
        "the rewrap stimulus must really change the column width")
    assert abs(table.rowViewportPosition(40) - anchored) <= 1, (
        "the visible editor's row moved while the columns changed")
    _assert_row_pinned(bench, 40, anchored, "visible active row")
    assert _settle_row_heights(bench)
    height_after = sum(table.rowHeight(position) for position in range(40))
    assert height_after > height_before, (
        "the columns changed but the visible rows above the anchor did not re-wrap")

    # The editor is the point of this test: it must still be visible and on
    # its row once the rewrap has finished.
    assert bench.inline_editor.isVisibleTo(bench)
    row_rect = table.visualRect(table.model().index(40, 2))
    assert bench.inline_editor.geometry().top() == row_rect.top() + 4

    # ---- scrolled away from the active row: the same real rewrap ---------
    bar.setValue(bar.value() + table.rowViewportPosition(40) + 1200)
    assert _settle_row_heights(bench)
    assert table.rowViewportPosition(40) < 0, "the active row must be off screen"
    width_before = table.columnWidth(1)
    bench.set_source_open(False)
    assert table.columnWidth(1) > width_before, (
        "the rewrap stimulus must really change the column width")
    # Opening/closing the panel re-places the inline editor synchronously via
    # sectionResized; with the active row above the viewport that entry point
    # moves the content before the debounced pass starts (P0-3a report §5.2).
    # Pick the row the pass will pin and measure it from after that entry
    # point, like the off-screen regression test.
    witness = table.rowAt(0)
    assert witness >= 0
    pinned = table.rowViewportPosition(witness)
    _assert_row_pinned(bench, witness, pinned, "off-screen active row")


def test_reveal_removes_its_effect_when_finished(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    owner = QWidget()
    owner.resize(200, 100)
    controller = motion.Motion(owner)
    controller.reveal("page", owner, kind="body")
    assert owner.graphicsEffect() is not None
    # A frame advances at most 34 ms, so slow frames make the transition last longer.
    assert _wait_for(lambda: owner.graphicsEffect() is None, 5000)


def test_page_slot_is_filled_by_its_page_and_reports_its_minimum(app):
    from folith.qt import components

    page = QWidget()
    page.setMinimumSize(300, 200)
    slot = components.PageSlot(page)
    assert slot.minimumSizeHint() == page.minimumSizeHint()
    slot.resize(800, 400)
    slot.show()
    assert page.geometry() == slot.rect()


@pytest.mark.parametrize("reduced", ["0", "1"])
def test_source_panel_fills_its_column_after_the_transition(bench, monkeypatch, reduced):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", reduced)
    bench._source_available = True
    before = bench.grid_card.width()
    bench.set_source_open(True)
    # The real columns have their final widths at once; only pictures move.
    column = bench.source_clip.width()
    assert column > 0 and bench.grid_card.width() < before
    assert _wait_for(lambda: not bench._motion.running("translation-columns"), 3000)
    assert bench.source_clip.width() == column
    assert bench.left_stack.geometry() == bench.source_clip.rect()
    bench.set_source_open(False)
    assert _wait_for(lambda: not bench._motion.running("translation-columns"), 3000)
    assert not bench.source_clip.isVisible() and bench.grid_card.width() == before


def test_check_and_repair_card_leaves_the_columns_alone(bench, app, monkeypatch):
    """检查与修复是从图标下面展开的卡片：开、关都不动三栏，Esc 收起后焦点回到编辑框。"""
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    bench.select_segment(1)
    sizes = bench.translation_split.sizes()
    bench.set_followup_drawer_open(True)
    assert not bench._motion.running("translation-columns")
    assert bench.translation_split.sizes() == sizes
    assert bench.followup_popover.isVisible()
    QTest.keyClick(bench.followup_popover, Qt.Key.Key_Escape)
    app.processEvents()
    assert not bench.followup_drawer_open()
    assert not bench.check_button.isChecked()
    assert bench.translation_split.sizes() == sizes
    assert bench.inspector_scroll.isVisible()


def test_column_rewrap_keeps_first_visible_row_anchored_when_active_row_is_off_screen(bench):
    """P0-3: an off-screen active row used to disable the scroll correction.

    ``_apply_row_height_chunk`` anchored on the active row and, when that row
    was outside the viewport, silently skipped the scroll correction.  Every
    visible row then moved by the summed height delta of the rows above it
    (985 px locally, 340 px on CI).  An off-screen active row now anchors on
    the first visible row, which exists regardless of where the active row is.
    """
    table = bench.segment_list
    header = table.horizontalHeader()
    # Columns 1/2 are Stretch sections, and setColumnWidth on a Stretch
    # section is undone inside the same call (no rewrap at all).  Make them
    # Interactive for this test so the stimulus is real.
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
    QTest.qWait(20)

    bench.select_segment(5)                 # active row far above the viewport
    QTest.qWait(30)
    bar = table.verticalScrollBar()
    bar.setValue(bar.value() + table.rowViewportPosition(60) - 120)
    assert _settle_row_heights(bench)
    assert table.rowViewportPosition(5) < 0, "the active row must be off screen"

    width_before = table.columnWidth(1)
    heights_before = sum(table.rowHeight(position) for position in range(60))
    table.setColumnWidth(1, max(120, width_before - 230))
    assert table.columnWidth(1) < width_before, "the rewrap stimulus must be real"

    # setColumnWidth re-places the inline editor synchronously through
    # sectionResized; that editor-height entry point is measured separately.
    # From here the row-height pass owns the viewport.
    witness = table.rowAt(0)
    before = table.rowViewportPosition(witness)
    bench._schedule_row_heights(reset=True)

    deadline = time.monotonic() + 8.0
    worst = 0
    while time.monotonic() < deadline:
        worst = max(worst, abs(table.rowViewportPosition(witness) - before))
        if not (bench._heights_pending or bench._height_timer.isActive()
                or bench._height_resize.isActive()):
            break
        QTest.qWait(10)
    worst = max(worst, abs(table.rowViewportPosition(witness) - before))
    assert worst <= 1, f"the first visible row moved {worst} px during the rewrap"
    heights_after = sum(table.rowHeight(position) for position in range(60))
    assert abs(heights_after - heights_before) > 200, "the rewrap must change heights"


def test_motion_stops_when_owner_hidden_or_closed(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")

    class _LifecycleOwner(QWidget):
        def __init__(self):
            super().__init__()
            self.controller = motion.Motion(self)

        def hideEvent(self, event):  # noqa: N802
            self.controller.stop_all(finalize=True)
            super().hideEvent(event)

        def closeEvent(self, event):  # noqa: N802
            self.controller.stop_all(finalize=True)
            super().closeEvent(event)

    owner = _LifecycleOwner()
    owner.resize(120, 60)
    owner.show()
    controller = owner.controller
    seen = []
    controller.animate("panel", 0.0, 1.0, seen.append, kind="panel")
    assert controller.running("panel")
    owner.hide()
    assert not controller.running("panel")
    assert seen[-1] == 1.0  # hidden widget jumps to final state, no timer left
    owner.show()
    controller.animate("panel-2", 0.0, 1.0, seen.append, kind="panel")
    assert controller.running("panel-2")
    owner.close()
    assert not controller.running("panel-2")
    owner.deleteLater()
