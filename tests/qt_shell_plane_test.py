"""外壳只有一种：侧栏一块底色，旁边的页面一直铺到窗口边。

任务库、项目、工作台（翻译社也在里面）都一样；换页时外壳的边和底色连续，不露缝、不闪白，
窗口也不会因为换页自己变大。
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

from folith.qt import frame_clock, style, theme
from qt_shell_previews_test import app, window  # noqa: F401,F811
from folith.qt.layout_direction import set_layout_direction  # noqa: E402


@pytest.fixture(params=["light", "dark"])
def look(request, app):  # noqa: F811
    style.set_current_theme(request.param)
    style.apply_theme(app, request.param)
    yield theme.tokens(request.param)
    style.set_current_theme("light")
    style.apply_theme(app, "light")


@pytest.fixture(params=[Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft],
                ids=["ltr", "rtl"])
def direction(request, app):  # noqa: F811
    set_layout_direction(app, request.param)
    yield request.param
    set_layout_direction(app, Qt.LayoutDirection.LeftToRight)


def _show(main, page) -> None:
    main.stack.setCurrentWidget(page)
    QApplication.processEvents()


def test_every_page_reaches_the_edges_of_the_window(window, app, direction):  # noqa: F811
    main = window["window"]
    rtl = direction == Qt.LayoutDirection.RightToLeft
    for page in (main.home, main.projects, main.workbench, main.home):
        _show(main, page)
        shell = main.centralWidget()
        rect = page.rect().translated(page.mapTo(shell, QPoint(0, 0)))
        side = main.sidebar_clip.width() if main.sidebar_clip.isVisible() else 0
        assert main.sidebar_clip.isVisible() == (page is not main.workbench)
        assert (rect.top(), rect.bottom()) == (0, shell.height() - 1)
        expected = (0, shell.width() - 1 - side) if rtl else (side, shell.width() - 1)
        assert (rect.left(), rect.right()) == expected
        assert main.stack_clip.mask().isEmpty() and page.mask().isEmpty(), "没有剪圆角"


def test_room_for_the_system_buttons_has_the_colour_of_the_page(window, app, look):  # noqa: F811
    sheet = window["window"].sheet
    sheet.set_top(28, "bg-surface")
    app.processEvents()
    assert sheet.content.y() == 28
    assert sheet.grab().toImage().pixelColor(5, 5) == theme.qcolor(look["bg-surface"])


def test_the_shell_is_continuous_while_pages_change(window, app, look, direction, monkeypatch):  # noqa: F811
    """每一帧的最下面一行：侧栏那段是侧栏的颜色，页面那段在两页的底色之间。"""
    main = window["window"]
    main.resize(1300, 800)
    app.processEvents()
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    clock = frame_clock.clock()
    clock._clients.clear()
    monkeypatch.setattr(clock, "_start", lambda _widget: None)
    shell, stage = main.centralWidget(), main._page_stage
    side = theme.qcolor(look["bg-shell"])
    grounds = [theme.qcolor(look[name]) for name in ("bg-library", "bg-page")]
    rtl = direction == Qt.LayoutDirection.RightToLeft

    def near(colour, low, high) -> bool:
        return all(min(a, b) - 2 <= c <= max(a, b) + 2 for a, b, c in zip(
            low.getRgb()[:3], high.getRgb()[:3], colour.getRgb()[:3]))

    for page in (main.workbench, main.home):
        main.stack.setCurrentWidget(page)
        assert stage.playing()
        edges = []
        while stage.playing():
            clock.beat(1 / 60)
            picture = shell.grab().toImage()
            ratio, y = picture.devicePixelRatio(), picture.height() - 2
            edge = stage._edge if stage.playing() else stage._live_edge()
            edges.append(edge)
            for x in range(1, shell.width() - 1, 7):
                if abs(x - edge) < 2:
                    continue
                at = shell.width() - 1 - x if rtl else x
                colour = picture.pixelColor(int(at * ratio), y)
                assert near(colour, side, side) if x < edge else near(colour, *grounds), (
                    x, edge, colour.name())
        assert edges == sorted(edges, reverse=page is main.workbench)
        app.processEvents()


def test_coming_back_does_not_widen_the_window(window, app):  # noqa: F811
    """工作台的最小宽度比任务库大：返回时不能拿「侧栏 + 工作台的最小宽度」把窗口撑开。"""
    main = window["window"]
    _show(main, main.workbench)
    need = main.workbench.minimumSizeHint().width()
    assert need > main.home.minimumSizeHint().width()
    main.resize(need + 20, 800)
    app.processEvents()
    main.sheet.minimumSizeHint()    # 用一会儿总会走到：外壳的布局记住了工作台的下限
    width = main.width()
    assert need <= width < need + main.home.SIDEBAR_WIDTH
    _show(main, main.home)
    assert main.width() == width
