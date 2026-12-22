"""The frame clock, the springs and the picture transitions built on them.

Every test steps the shared clock by hand (``beat(1 / 60)``), so what it proves
does not depend on how fast the machine is.
"""
from __future__ import annotations

import gc
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QLabel, QLineEdit, QPushButton, QSplitter, QStackedWidget, QVBoxLayout, QWidget)

from folith.qt import components, frame_clock, motion, transitions

FRAME = 1 / 60


@pytest.fixture()
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def clock(app, monkeypatch):
    """The real clock without its own timer: only ``beat`` moves anything."""
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    current = frame_clock.clock()
    current._clients.clear()
    monkeypatch.setattr(current, "_start", lambda _widget: None)
    yield current
    current._clients.clear()


def _finish(clock, frames=200):
    for _ in range(frames):
        if not clock.active():
            return
        clock.beat(FRAME)
    raise AssertionError("the transition did not come to rest")


def _coloured(colour: str) -> QWidget:
    widget = QWidget()
    widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    widget.setStyleSheet(f"background: {colour};")
    return widget


@pytest.fixture()
def pages(app):
    host = QWidget()
    host.resize(200, 120)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    stack = QStackedWidget()
    layout.addWidget(stack)
    first, second = _coloured("#ff0000"), _coloured("#0000ff")
    stack.addWidget(first)
    stack.addWidget(second)
    host.show()
    app.processEvents()
    yield host, stack, first, second
    host.hide()
    host.deleteLater()


# ---- springs ----------------------------------------------------------------

@pytest.mark.parametrize("kind", [k for k in motion.DURATION if k not in motion.EASING])
def test_spring_arrives_in_its_time_without_overshoot(clock, kind):
    owner = QWidget()
    values = []
    motion.Motion(owner).animate("k", 0.0, 100.0, values.append, kind=kind)
    frames = 0
    while clock.active():
        clock.beat(FRAME)
        frames += 1
    assert values == sorted(values) and max(values) == 100.0
    assert frames * FRAME <= motion.DURATION[kind] / 1000 * 1.6


def test_spring_does_not_depend_on_the_frame_rate(clock):
    ends = []
    for rate, count in ((60, 6), (120, 12), (30, 3)):
        owner, values = QWidget(), []
        controller = motion.Motion(owner)
        controller.animate("k", 0.0, 1.0, values.append)
        for _ in range(count):
            clock.beat(1 / rate)
        ends.append(values[-1])
        controller.stop("k")
        clock.beat(FRAME)
    assert max(ends) - min(ends) < 1e-6


def test_reversal_continues_from_the_picture_at_its_speed(clock):
    owner, values = QWidget(), []
    controller = motion.Motion(owner)
    done = []
    controller.animate("k", 0.0, 100.0, values.append, finished=lambda: done.append("there"))
    for _ in range(4):
        clock.beat(FRAME)
    before = values[-1] - values[-2]
    turned_at = values[-1]
    controller.animate("k", turned_at, 0.0, values.append, finished=lambda: done.append("back"))
    assert values[-1] == turned_at, "no jump at the moment of the reversal"
    clock.beat(FRAME)
    after = values[-1] - turned_at
    # It was moving forwards: it slows down first, it does not bounce off.
    assert after > -before
    assert controller.velocity("k") < before / FRAME
    _finish(clock)
    assert values[-1] == 0.0 and done == ["back"]


def test_many_quick_requests_never_queue_and_never_jump(clock):
    owner, values = QWidget(), [0.0]
    controller = motion.Motion(owner)
    done = []
    for i in range(20):
        target = 100.0 * ((i + 1) % 2)
        controller.animate("k", values[-1], target, values.append,
                           finished=lambda t=target: done.append(t))
        clock.beat(FRAME)
        clock.beat(FRAME)
    steps = [abs(b - a) for a, b in zip(values, values[1:])]
    assert max(steps) < 40, "one frame never covers the whole way"
    _finish(clock)
    assert values[-1] == 0.0 and done == [0.0]


# ---- lifetime ---------------------------------------------------------------

def test_no_event_filter_is_installed_on_the_owner(app):
    """A filter on the owner is still called while the owner is being destroyed."""
    assert "eventFilter" not in vars(motion.Motion)


def test_owner_destroyed_in_the_middle_is_silent(app, clock):
    owner = QWidget()
    owner.show()
    values, done = [], []
    controller = motion.Motion(owner)
    controller.animate("k", 0.0, 1.0, values.append, finished=lambda: done.append(1))
    clock.beat(FRAME)
    owner.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    del owner, controller
    gc.collect()
    count = len(values)
    clock.beat(FRAME)
    clock.beat(FRAME)
    assert not clock.active() and len(values) == count and not done


def test_a_failing_setter_does_not_stop_other_transitions(app, clock, monkeypatch):
    reported = []
    monkeypatch.setattr(frame_clock.sys, "excepthook", lambda *error: reported.append(error))
    broken, healthy = QWidget(), QWidget()
    calls = []

    def fail(value):
        calls.append(value)
        if value:
            raise RuntimeError("view is gone")

    values = []
    bad, good = motion.Motion(broken), motion.Motion(healthy)
    bad.animate("k", 0.0, 1.0, fail)
    good.animate("k", 0.0, 1.0, values.append)
    _finish(clock)
    assert reported and values[-1] == 1.0


def test_clock_is_idle_when_nothing_moves(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    current = frame_clock.clock()
    owner = QWidget()
    done = []
    motion.Motion(owner).animate("k", 0.0, 1.0, lambda _v: None, finished=lambda: done.append(1))
    assert current._timer.isActive()
    for _ in range(300):
        QTest.qWait(10)
        if done:
            break
    assert done and not current.active() and not current._timer.isActive()


def test_watchdog_moves_transitions_when_the_display_is_silent(app, monkeypatch):
    """A sleeping screen sends no frames; the layout must still get its end state."""
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    current = frame_clock.clock()
    current._clients.clear()

    def start(_widget):
        current._last = current._last_beat = 0.0
        current._timer.start(frame_clock._WATCHDOG_MS)

    monkeypatch.setattr(current, "_start", start)
    owner, done = QWidget(), []
    motion.Motion(owner).animate("k", 0.0, 1.0, lambda _v: None, kind="select",
                                 finished=lambda: done.append(1))
    for _ in range(600):
        QTest.qWait(10)
        if done:
            break
    assert done


def test_display_beats_are_paced_when_a_platform_answers_too_often(app, clock, monkeypatch):
    """Without a display link Qt answers every few milliseconds."""
    now = [100.0]
    monkeypatch.setattr(frame_clock.time, "perf_counter", lambda: now[0])
    beats = []
    monkeypatch.setattr(clock, "beat", lambda seconds=None: beats.append(now[0]))
    clock._clients.append(object())
    clock._period, clock._due = FRAME, 0.0
    while now[0] < 101.0:
        clock._display_beat()
        now[0] += 0.005
    assert 57 <= len(beats) <= 63
    # A real display link, a little early or late, never loses a frame.
    beats.clear()
    clock._due = 0.0
    for i in range(60):
        now[0] = 200.0 + i * FRAME + (0.004 if i % 3 == 0 else 0.0)
        clock._display_beat()
    assert len(beats) == 60


# ---- pictures ---------------------------------------------------------------

def test_page_switch_is_real_at_once_and_only_its_picture_fades(app, clock, pages):
    host, stack, first, second = pages
    transitions.switch(stack, second)
    stage = stack._page_fade
    assert stack.currentWidget() is second, "the page is live before the first frame"
    assert stage.isVisible() and stage.testAttribute(
        Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    red = host.grab().toImage().pixelColor(50, 50)
    assert red.red() > 200 and red.blue() < 60, "still the old picture: no flash"
    mixes = []
    while clock.active():
        clock.beat(FRAME)
        mixes.append(host.grab().toImage().pixelColor(50, 50).blue())
    assert mixes == sorted(mixes) and mixes[-1] > 250
    assert not stage.isVisible() and stage._before is None and stage._after is None


def test_page_switch_keeps_focus_and_accepts_input_during_the_fade(app, clock, pages):
    host, stack, _first, second = pages
    edit = QLineEdit(second)
    edit.setGeometry(10, 10, 100, 24)
    edit.show()
    transitions.switch(stack, second)
    host.activateWindow()
    edit.setFocus()
    clock.beat(FRAME)
    clock.beat(FRAME)
    QTest.keyClicks(edit, "abc")
    assert edit.text() == "abc" and edit.hasFocus()
    _finish(clock)
    assert edit.hasFocus()


def test_switching_back_halfway_starts_from_the_picture_on_screen(app, clock, pages):
    host, stack, first, second = pages
    transitions.switch(stack, second)
    for _ in range(4):
        clock.beat(FRAME)
    halfway = host.grab().toImage().pixelColor(50, 50)
    transitions.switch(stack, first)
    now = host.grab().toImage().pixelColor(50, 50)
    assert abs(now.red() - halfway.red()) <= 3 and abs(now.blue() - halfway.blue()) <= 3
    _finish(clock)
    assert host.grab().toImage().pixelColor(50, 50) == QColor("#ff0000")


def test_reduced_motion_switches_without_a_stage(app, clock, pages, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    _host, stack, _first, second = pages
    transitions.switch(stack, second)
    assert stack.currentWidget() is second
    assert not clock.active() and not stack._page_fade.isVisible()


def test_content_that_arrives_during_a_transition_is_shown_by_it(app, clock, pages):
    host, stack, first, second = pages
    transitions.switch(stack, second)
    clock.beat(FRAME)
    clock.beat(FRAME)
    second.setStyleSheet("background: #00ff00;")
    transitions.changed(second)
    clock.beat(FRAME)
    clock.beat(FRAME)
    clock.beat(FRAME)
    seen = host.grab().toImage().pixelColor(50, 50)
    assert seen.green() > 40 and seen.blue() < 40, seen.name()
    # Turned round before that picture was taken: it belongs to the past now.
    transitions.changed(second)
    transitions.switch(stack, first)
    _finish(clock)
    assert host.grab().toImage().pixelColor(50, 50) == QColor("#ff0000")
    transitions.changed(second)  # nothing covers it any more: no work, no error
    assert not clock.active()


def test_only_the_part_that_changed_is_taken_again(app, clock, pages, monkeypatch):
    host, stack, _first, second = pages
    label = QWidget(second)
    label.setGeometry(20, 10, 60, 30)
    label.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    label.setStyleSheet("background: #00ff00;")
    label.show()
    transitions.switch(stack, second)
    clock.beat(FRAME)
    stage, taken = stack._page_fade, []
    below = stage._picture_below
    monkeypatch.setattr(stage, "_picture_below",
                        lambda part=None: (taken.append(part), below(part))[1])
    label.setStyleSheet("background: #ffffff;")
    transitions.changed(label)
    clock.beat(FRAME)
    clock.beat(FRAME)
    assert [part.getRect() for part in taken] == [(20, 10, 60, 30)]
    picture = stage._after.toImage()
    ratio = picture.devicePixelRatio()
    assert picture.pixelColor(int(40 * ratio), int(20 * ratio)) == QColor("#ffffff")
    assert picture.pixelColor(int(120 * ratio), int(80 * ratio)) == QColor("#0000ff")
    _finish(clock)


def test_a_page_inside_a_moving_page_does_not_start_its_own_transition(app, clock, pages):
    host, stack, _first, second = pages
    layout = QVBoxLayout(second)
    inner = QStackedWidget()
    layout.addWidget(inner)
    green, yellow = _coloured("#00ff00"), _coloured("#ffff00")
    inner.addWidget(green)
    inner.addWidget(yellow)
    transitions.switch(stack, second)
    clock.beat(FRAME)
    transitions.switch(inner, yellow)
    assert inner.currentWidget() is yellow and not inner._page_fade.isVisible()
    _finish(clock)
    assert host.grab().toImage().pixelColor(100, 60) == QColor("#ffff00")
    transitions.switch(inner, green)  # alone again: it moves
    assert inner._page_fade.isVisible()
    _finish(clock)


def test_sheet_keeps_its_gap_at_the_outer_edge_in_both_directions(app):
    from folith.qt.components import Sheet

    page = QWidget()
    sheet = Sheet(page)
    sheet.resize(400, 300)
    sheet.show()
    assert (page.x(), sheet.width() - page.geometry().right() - 1) == (0, Sheet.GAP)
    sheet.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    app.processEvents()
    assert (page.x(), sheet.width() - page.geometry().right() - 1) == (Sheet.GAP, 0)
    assert sheet._sheet_rect().left() == Sheet.GAP
    sheet.hide()
    sheet.deleteLater()


def test_when_done_runs_once_and_only_after_the_page_is_live(app, clock, pages):
    _host, stack, _first, second = pages
    transitions.switch(stack, second)
    done = []
    stack._page_fade.when_done(lambda: done.append(stack._page_fade.isVisible()))
    clock.beat(FRAME)
    assert not done
    _finish(clock)
    assert done == [False]
    stack._page_fade.when_done(lambda: done.append("now"))
    assert done == [False, "now"]


def test_host_destroyed_during_a_page_switch(app, clock):
    host = QWidget()
    host.resize(100, 100)
    layout = QVBoxLayout(host)
    stack = QStackedWidget()
    layout.addWidget(stack)
    pages = [_coloured("#111111"), _coloured("#eeeeee")]
    for page in pages:
        stack.addWidget(page)
    host.show()
    app.processEvents()
    transitions.switch(stack, pages[1])
    clock.beat(FRAME)
    host.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    clock.beat(FRAME)
    transitions.changed(QWidget())
    assert not clock.active() and not transitions._covering


# ---- columns ----------------------------------------------------------------

@pytest.fixture(params=[Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft])
def columns(app, request):
    host = QWidget()
    host.resize(600, 200)
    host.setLayoutDirection(request.param)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    split = QSplitter()
    split.setHandleWidth(0)
    side, main = _coloured("#00ff00"), _coloured("#0000ff")
    # Like the real cards: the page shows at the very corner of a column.
    side.setStyleSheet("background: #00ff00; border: 1px solid #ffffff;")
    main.setStyleSheet("background: #0000ff; border: 1px solid #ffffff;")
    split.addWidget(side)
    split.addWidget(main)
    layout.addWidget(split)
    side.hide()
    host.show()
    app.processEvents()
    stage = transitions.ColumnStage(split, main, driver=motion.Motion(split),
                                    key="columns", kind="source")

    def toggle(open_):
        stage.hold()
        side.setVisible(open_)
        split.setSizes([200, 400] if open_ else [0, 600])
        app.processEvents()
        stage.play()

    yield host, split, main, stage, toggle, request.param == Qt.LayoutDirection.RightToLeft
    host.hide()
    host.deleteLater()


def _side_width(host) -> int:
    image = host.grab().toImage()
    ratio = image.devicePixelRatio()
    y = image.height() // 2
    return round(sum(image.pixelColor(x, y) == QColor("#00ff00")
                     for x in range(image.width())) / ratio)


def test_column_glides_in_from_its_own_side_and_the_text_is_laid_out_once(app, clock, columns):
    host, _split, main, stage, toggle, rtl = columns
    widths = []
    resized = main.resizeEvent
    main.resizeEvent = lambda event: (widths.append(event.size().width()), resized(event))
    toggle(True)
    seen = []
    while clock.active():
        clock.beat(FRAME)
        seen.append(_side_width(host))
        image = host.grab().toImage()
        edge = image.pixelColor(image.width() - 4 if rtl else 3, image.height() // 2)
        if 8 < seen[-1] < 190:
            assert edge == QColor("#00ff00"), "it is attached to its own edge of the window"
    assert len(set(widths)) == 1, f"the main column was laid out more than once: {widths}"
    assert seen == sorted(seen) and seen[-1] == 198 and len(set(seen)) > 6
    assert not stage.isVisible()


def test_column_reversal_has_no_jump(app, clock, columns):
    host, _split, _main, _stage, toggle, _rtl = columns
    toggle(True)
    for _ in range(5):
        clock.beat(FRAME)
    before = _side_width(host)
    assert 10 < before < 195
    toggle(False)
    clock.beat(FRAME)
    seen = [before, _side_width(host)]
    while clock.active():
        clock.beat(FRAME)
        seen.append(_side_width(host))
    assert abs(seen[1] - before) <= 40
    assert max(abs(b - a) for a, b in zip(seen, seen[1:])) <= 40
    assert seen[-1] == 0


# ---- popover ----------------------------------------------------------------

@pytest.fixture()
def popover(app):
    window = QWidget()
    window.resize(500, 400)
    anchor = QPushButton("anchor", window)
    window.show()
    app.processEvents()
    popup = components.Popover("Details", QLabel("content"), anchor)
    yield window, anchor, popup
    popup.dismiss_immediately()
    window.hide()
    window.deleteLater()


@pytest.mark.parametrize("tether", [False, True])
def test_popover_has_its_final_layout_from_the_first_frame(app, clock, popover, tether):
    _window, anchor, popup = popover
    assert popup.open_at(anchor, tether=tether)
    assert popup.isVisible() and popup.body.isVisible(), "never an empty shell"
    size, body = popup.size(), popup.body.geometry()
    places = [popup.y()]
    while clock.active():
        clock.beat(FRAME)
        places.append(popup.y())
        assert popup.size() == size and popup.body.geometry() == body
    assert popup.windowOpacity() == 1.0 and popup.body.mask().isEmpty()
    assert max(places) - min(places) <= popup.SLIDE


def test_popover_closes_at_once_and_a_picture_without_input_fades(app, clock, popover):
    _window, anchor, popup = popover
    closed = []
    popup.closed.connect(lambda: closed.append(1))
    popup.open_at(anchor)
    _finish(clock)
    popup.close()
    assert not popup.isVisible() and closed == [1], "the page has its input back"
    ghost = popup._ghost
    assert ghost.isVisible()
    assert ghost.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert ghost.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    _finish(clock)
    assert not ghost.isVisible() and ghost._picture.isNull()


def test_popover_reopened_while_fading_continues_and_reuses_its_window(app, clock, popover):
    _window, anchor, popup = popover
    popup.open_at(anchor)
    _finish(clock)
    popup.close()
    clock.beat(FRAME)
    clock.beat(FRAME)
    ghost = popup._ghost
    left = ghost.windowOpacity()
    assert 0.0 < left < 1.0
    popup.open_at(anchor)
    assert popup._shown_share == pytest.approx(left) and not ghost.isVisible()
    _finish(clock)
    popup.close()
    assert popup._ghost is ghost
    popup.dismiss_immediately()
    _finish(clock)


def test_popover_owner_destroyed_while_it_fades(app, clock):
    window = QWidget()
    anchor = QPushButton("anchor", window)
    window.show()
    popup = components.Popover("Details", QLabel("content"), anchor)
    popup.open_at(anchor)
    clock.beat(FRAME)
    popup.close()
    window.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    clock.beat(FRAME)
    clock.beat(FRAME)
    assert not clock.active()


# ---- effects ----------------------------------------------------------------

def test_reveal_draws_the_widget_in_its_own_place(app, clock):
    widget = _coloured("#0000ff")
    widget.resize(80, 40)
    widget.show()
    controller = motion.Motion(widget)
    controller.reveal("page", widget, travel=0)
    for _ in range(8):
        clock.beat(FRAME)
    image = widget.grab().toImage()
    corners = [QPoint(1, 1), QPoint(image.width() - 2, image.height() - 2)]
    assert len({image.pixelColor(corner).name() for corner in corners}) == 1
    assert image.pixelColor(corners[0]).blue() > 100
    _finish(clock)
    assert widget.graphicsEffect() is None
    widget.deleteLater()


def test_paper_flight_lands_when_the_page_is_live(app, clock, pages):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QPixmap

    host, stack, _first, second = pages
    picture = QPixmap(20, 30)
    picture.fill(QColor("#ffffff"))
    transitions.switch(stack, second)
    stage = stack._page_fade
    landed = []
    components.DocumentFlight(host, picture, QRectF(0, 0, 100, 100), QRectF(150, 80, 20, 30),
                              opening=False, stage=stage,
                              on_done=lambda: landed.append(stage.isVisible()))
    _finish(clock)
    assert landed == [False]
