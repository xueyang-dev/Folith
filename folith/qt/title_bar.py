"""窗口顶边由谁让位：系统按钮画在内容上面时，当前页面怎么避开它们。

macOS 上内容铺到标题栏底下（见 ``platform_ui.configure_title_bar``），红绿灯仍由系统画在
左上角。有侧栏的页面由侧栏让开；工作台没有侧栏，顶栏自己给红绿灯留位置，红绿灯在这一行
里居中。Windows 和 Linux 保留原生标题栏，安全区是 0，什么都不用让。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt

from . import platform_ui
from .library_view import HomeView
from .workbench_header import WorkbenchHeader

#: 这些时候系统会把红绿灯放回默认位置。
_RESETS = frozenset({QEvent.Type.Resize, QEvent.Type.WindowStateChange, QEvent.Type.Show,
                     QEvent.Type.ActivationChange, QEvent.Type.WindowTitleChange,
                     QEvent.Type.PaletteChange})


class ButtonKeeper(QObject):
    """系统把红绿灯放回默认位置后，再挪到顶栏那一行的中间。"""

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        window.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt naming
        window = getattr(self, "_window", None)
        if watched is window and event.type() in _RESETS and in_header(window):
            align(window)
            if event.type() == QEvent.Type.WindowStateChange:
                sync(window)
        return False


def in_header(window) -> bool:
    return window.stack.currentWidget() is window.workbench


def safe_top(window) -> int:
    handle = window.windowHandle()
    return handle.safeAreaMargins().top() if handle is not None else 0


def align(window) -> int:
    wanted = in_header(window) and safe_top(window) > 0
    return platform_ui.align_window_buttons(window, WorkbenchHeader.HEIGHT if wanted else 0)


def sync(window) -> None:
    """所有页面都铺到窗口边；按当前页面决定谁来让开系统按钮。"""
    top, bare = safe_top(window), in_header(window)
    rtl = window.layoutDirection() == Qt.LayoutDirection.RightToLeft
    home = window.stack.currentWidget() is window.home
    # 从右到左时侧栏在另一边，页面自己在上面留一条同色的底。
    window.sheet.set_top(top if rtl and not bare else 0, "bg-library" if home else "bg-page")
    window.home.set_top_inset(top)
    window.workbench.header.set_window_inset(align(window))
    window._drag_height = 0 if bare else HomeView.HEADER_HEIGHT if top else 0
    platform_ui.hide_window_title(window)
