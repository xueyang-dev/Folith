"""浮层必须整个落在窗口里：从右到左时，锚点在窗口的另一端。"""
from __future__ import annotations

import pytest

# ruff: noqa: F811 - pytest fixtures imported from the window suite

from qt_client_window_test import client, qt_app  # noqa: F401
from qt_editorial_studio_test import _open
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from folith.qt import components, i18n
from folith.qt.layout_direction import set_layout_direction  # noqa: E402

#: 浮层自己的矩形四周有一圈透明的投影留白。
SHADOW = 11


def _panel(popover) -> QRect:
    return QRect(popover.mapToGlobal(QPoint(0, 0)), popover.size()).adjusted(
        SHADOW, 0, -SHADOW, -SHADOW)


def _global(widget) -> QRect:
    return QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())


@pytest.fixture()
def read_in(qt_app):
    """换界面语言和书写方向；``client`` 会先把语言设回中文，所以要在它之后调用。"""
    def apply(code):
        i18n.set_language(code)
        set_layout_direction(qt_app, Qt.LayoutDirection.RightToLeft if i18n.is_rtl()
                                  else Qt.LayoutDirection.LeftToRight)
    yield apply
    apply("zh-CN")


@pytest.mark.parametrize("reading", ["zh-CN", "en", "ar"])
def test_header_popovers_open_inside_the_window(client, read_in, reading):
    window, app = client["window"], client["app"]
    read_in(reading)
    set_layout_direction(window, app.layoutDirection())
    bench = _open(client)
    bench.studio.enter_workbench()
    app.processEvents()
    bench.studio.members["details"].click()
    assert bench.details_popover.isVisible()
    assert _global(window).contains(_panel(bench.details_popover)), reading
    # 和 ⓘ 长成一块：开口就在按钮下面。
    anchor = _global(bench.details_tab)
    middle = _global(window).center().x()
    assert (anchor.center().x() < middle) == (reading == "ar"), "从右到左时 ⓘ 在左边"
    left, right = (bench.details_popover.x() + x for x in bench.details_popover._neck)
    assert anchor.left() <= left < right <= anchor.right() + 1
    bench.details_popover.dismiss_immediately()

    bench.open_activity()
    assert bench.activity_popover.isVisible()
    assert _global(window).contains(_panel(bench.activity_popover)), reading
    bench.activity_popover.dismiss_immediately()

    bench.set_followup_drawer_open(True)
    assert bench.followup_popover.isVisible()
    assert _global(window).contains(_panel(bench.followup_popover)), reading
    bench.followup_popover.dismiss_immediately()


@pytest.mark.parametrize("options", [
    {}, {"align": "left"}, {"align": "center"}, {"align": "center", "tether": True},
    {"align": "center", "tether": True, "flush": True}], ids=str)
@pytest.mark.parametrize("edge", ["left", "right"])
@pytest.mark.parametrize("reading", ["en", "ar"])
def test_no_combination_leaves_the_screen(qt_app, read_in, reading, options, edge):
    """锚点贴着屏幕边、浮层比剩下的地方宽时，往里挪，不能伸出去。"""
    read_in(reading)
    area = QApplication.primaryScreen().availableGeometry()
    host = QWidget()
    host.setGeometry(area.left() if edge == "left" else area.right() - 200, area.top() + 40, 200, 120)
    anchor = QPushButton("x", host)
    anchor.setGeometry(0 if edge == "left" else 160, 10, 40, 30)
    host.show()
    qt_app.processEvents()
    popover = components.Popover("t", QLabel("content"), host)
    try:
        assert popover.open_at(anchor, **options)
        assert area.contains(_panel(popover)), (_panel(popover), area)
    finally:
        popover.dismiss_immediately()
        host.close()
        host.deleteLater()
