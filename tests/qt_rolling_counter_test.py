"""Tests for the Bencho-inspired :class:`folith.qt.rolling_counter.RollingCounter`."""
from __future__ import annotations

import math
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import components, style, theme  # noqa: E402
from folith.qt.rolling_counter import RollingCounter, spring_of  # noqa: E402


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    style.apply_theme(instance, "light")
    yield instance
    style.apply_theme(instance, "light")


def test_spring_of_matches_bencho_damping_ratio_targets():
    def zeta(tune: float) -> float:
        k, d = spring_of(tune)
        return -math.log(d) / (2.0 * math.sqrt(k))

    assert 0.80 <= zeta(0) <= 0.90     # heavy, arrives without a ring (~0.85)
    assert 0.38 <= zeta(50) <= 0.45    # balanced (~0.41)
    assert 0.17 <= zeta(100) <= 0.23   # lively, two visible rebounds (~0.20)
    assert zeta(0) > zeta(50) > zeta(100)


def test_component_reexported_from_components():
    assert components.RollingCounter is RollingCounter


def test_buttons_keyboard_and_clamping(app):
    counter = RollingCounter(4, minimum=1, maximum=16, size="md")
    counter.resize(counter.sizeHint())
    counter.show()
    app.processEvents()
    seen: list[int] = []
    counter.valueChanged.connect(seen.append)
    try:
        # Click plus and minus keys via mouse events.
        plus_pt = counter.plus_rect().center().toPoint()
        minus_pt = counter.minus_rect().center().toPoint()
        QTest.mouseClick(counter, Qt.MouseButton.LeftButton, pos=plus_pt)
        assert counter.value() == 5
        QTest.mouseClick(counter, Qt.MouseButton.LeftButton, pos=minus_pt)
        assert counter.value() == 4

        # Keyboard arrows, PageUp/Down, Home/End.
        QTest.keyClick(counter, Qt.Key.Key_Up)
        assert counter.value() == 5
        QTest.keyClick(counter, Qt.Key.Key_PageUp)
        assert counter.value() == 15
        QTest.keyClick(counter, Qt.Key.Key_End)
        assert counter.value() == 16
        # Clamped at maximum: another Up does not emit.
        count_before = len(seen)
        QTest.keyClick(counter, Qt.Key.Key_Up)
        assert counter.value() == 16 and len(seen) == count_before

        QTest.keyClick(counter, Qt.Key.Key_Home)
        assert counter.value() == 1
        count_before = len(seen)
        QTest.mouseClick(counter, Qt.MouseButton.LeftButton, pos=minus_pt)
        assert counter.value() == 1 and len(seen) == count_before
    finally:
        counter.close()


def test_vertical_drag_scrubs_up_for_more_and_down_for_less(app):
    counter = RollingCounter(50, minimum=0, maximum=200, size="lg")
    counter.resize(counter.sizeHint())
    counter.show()
    app.processEvents()
    try:
        center = counter.number_rect().center().toPoint()
        QTest.mousePress(counter, Qt.MouseButton.LeftButton, pos=center)
        # Dragging UP by 36px at 12px/step adds +3.
        QTest.mouseMove(counter, QPoint(center.x(), center.y() - 36))
        assert counter.value() == 53
        # Dragging DOWN by 24px subtracts -2.
        QTest.mouseMove(counter, QPoint(center.x(), center.y() - 12))
        assert counter.value() == 51
        QTest.mouseRelease(counter, Qt.MouseButton.LeftButton,
                           pos=QPoint(center.x(), center.y() - 12))
    finally:
        counter.close()


def test_odometer_counts_forward_across_carry_and_parks_spring(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    counter = RollingCounter(9, minimum=0, maximum=99999, size="lg", stagger=15)
    counter.resize(counter.sizeHint())
    counter.show()
    app.processEvents()
    try:
        counter.bump(1)
        assert counter.value() == 10
        assert counter.is_animating() is True
        # Advance ticks until spring settles and parks itself.
        for _ in range(180):
            if not counter.is_animating():
                break
            QTest.qWait(10)
        assert counter.is_animating() is False
        # Ones column counted forward to 10 (not backward to 0); tens to 1.
        assert counter._cols[0].pos == pytest.approx(10.0)
        assert counter._cols[1].pos == pytest.approx(1.0)
    finally:
        counter.close()


def test_reduced_motion_snaps_without_starting_animation(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    counter = RollingCounter(95, minimum=0, maximum=99999, size="lg")
    counter.resize(counter.sizeHint())
    counter.show()
    app.processEvents()
    try:
        counter.bump(10)
        assert counter.value() == 105
        assert counter.is_animating() is False
        assert counter._cols[0].pos == 105.0
        assert counter._cols[1].pos == 10.0
        assert counter._cols[2].pos == 1.0
    finally:
        counter.close()


def test_pill_hugs_visible_digits_and_grows_for_separator(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    counter = RollingCounter(9, minimum=0, maximum=99999, size="lg")
    try:
        w1 = counter.sizeHint().width()
        counter.setValue(99)
        w2 = counter.sizeHint().width()
        counter.setValue(1000)
        w4 = counter.sizeHint().width()
        assert w1 < w2 < w4
        counter.setValue(5)
        assert counter.sizeHint().width() == w1
    finally:
        counter.close()


def test_renders_with_active_theme_tokens_in_light_and_dark(app):
    counter = RollingCounter(1284, minimum=0, maximum=99999, size="lg")
    counter.resize(counter.sizeHint())
    counter.show()
    try:
        style.apply_theme(app, "light")
        counter.clearFocus()
        app.processEvents()
        light_img = counter.grab().toImage()

        style.apply_theme(app, "dark")
        counter.clearFocus()
        app.processEvents()
        dark_img = counter.grab().toImage()

        # Sample a slab pixel just above the digit window: must match bg-surface
        # in each theme and visibly change when switching themes.
        x = int(counter.number_rect().center().x())
        y = 2
        light_px = light_img.pixelColor(x, y)
        dark_px = dark_img.pixelColor(x, y)
        expected_light = theme.qcolor(theme.tokens("light")["bg-surface"])
        expected_dark = theme.qcolor(theme.tokens("dark")["bg-surface"])
        assert (light_px.red(), light_px.green(), light_px.blue()) == (
            expected_light.red(), expected_light.green(), expected_light.blue())
        assert (dark_px.red(), dark_px.green(), dark_px.blue()) == (
            expected_dark.red(), expected_dark.green(), expected_dark.blue())
        assert light_px != dark_px

        # Keyboard focus reveals the :focus-visible accent ring.
        style.apply_theme(app, "light")
        counter.setFocus(Qt.FocusReason.TabFocusReason)
        app.processEvents()
        focused_px = counter.grab().toImage().pixelColor(x, y)
        assert focused_px != light_px
    finally:
        style.apply_theme(app, "light")
        counter.close()


def test_task_setup_concurrency_uses_rolling_counter(app):
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    try:
        assert isinstance(panel.concurrency_box, RollingCounter)
        assert panel.concurrency_box.minimum() == 1
        assert panel.concurrency_box.maximum() == 16
        assert panel.concurrency_box.value() == 4
        panel.concurrency_box.bump(2)
        assert panel.concurrency_box.value() == 6
    finally:
        panel.close()
