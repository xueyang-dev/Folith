"""设置窗口的骨架：左边一列页面（浅灰底），右边是当前页（白底）。

列表的一行就是任务库侧栏的那一行（:class:`folith.qt.library_sidebar.NavItem`）。macOS 上内容
铺到标题栏底下，红绿灯落在左栏顶上；Windows 和 Linux 保留原生标题栏，不用让。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QStackedWidget, QVBoxLayout, QWidget,
)

from . import i18n
from . import theme as theme_module
from .delivery_header import DeliveryFooter
from .dialog_fit import MARGIN as SCREEN_MARGIN, available_area
from .library_sidebar import NavItem

#: 右侧内容的左右边距。
PAGE_MARGIN = 34


class SettingsNav(QWidget):
    """一列页面。上下方向键在列表里移动并切换，和任务库的侧栏一样。"""

    picked = Signal(str)
    WIDTH = (200, 248)      # 长语言放宽一点，再长就省略（悬停有全名）
    TOP = theme_module.SPACE["lg"]

    def __init__(self, pages, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsNav")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAccessibleName(i18n.tr('设置'))
        self._column = QVBoxLayout(self)
        self._column.setSpacing(0)
        self.set_top_inset(0)
        self.buttons: dict[str, NavItem] = {}
        group = QButtonGroup(self)
        group.setExclusive(True)
        needed = 0
        for key, icon, label in pages:
            button = NavItem(i18n.tr(label), icon)
            button.clicked.connect(lambda _checked=False, value=key: self.picked.emit(value))
            group.addButton(button)
            self._column.addWidget(button)
            self.buttons[key] = button
            needed = max(needed, QFontMetrics(button.label_font()).horizontalAdvance(i18n.tr(label)))
        self._column.addStretch(1)
        chrome = 2 * (NavItem.PAD + theme_module.SPACE["sm"]) + NavItem.ICON + NavItem.GAP + 6
        self.setFixedWidth(min(self.WIDTH[1], max(self.WIDTH[0], needed + chrome)))

    def set_top_inset(self, top: int) -> None:
        """系统按钮画在这一栏上面时让出的高度。"""
        side = theme_module.SPACE["sm"]
        self._column.setContentsMargins(side, max(self.TOP, top + theme_module.SPACE["lg"]),
                                        side, side)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """↑ ↓ 换页：到头就停，不绕回去。"""
        step = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1}.get(event.key())
        keys = list(self.buttons)
        current = next((key for key, button in self.buttons.items() if button.isChecked()), keys[0])
        if step is None:
            super().keyPressEvent(event)
            return
        target = keys[min(len(keys) - 1, max(0, keys.index(current) + step))]
        self.buttons[target].setFocus(Qt.FocusReason.TabFocusReason)
        if target != current:
            self.picked.emit(target)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """列表以外的空白处可以拖动窗口（标题栏的底已经是这一栏了）。"""
        handle = self.window().windowHandle()
        if (event.button() == Qt.MouseButton.LeftButton and handle is not None
                and handle.safeAreaMargins().top() and handle.startSystemMove()):
            event.accept()
            return
        super().mousePressEvent(event)


class SettingsPlane(QWidget):
    """右边那块白底：一叠页面 + 只在需要时出现的底栏。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPlane")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._column = QVBoxLayout(self)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(0)
        self.stack = QStackedWidget()
        self._column.addWidget(self.stack, 1)
        self.footer = QFrame()
        self.footer.setObjectName("settingsFooter")
        self.footer.setMinimumHeight(DeliveryFooter.HEIGHT)
        self.footer_row = QHBoxLayout(self.footer)
        self.footer_row.setContentsMargins(PAGE_MARGIN, theme_module.SPACE["sm"],
                                           PAGE_MARGIN, theme_module.SPACE["sm"])
        self.footer_row.setSpacing(theme_module.SPACE["md"])
        self._column.addWidget(self.footer)

    def set_top_inset(self, top: int) -> None:
        """从右到左时系统按钮落在这一边：上面留一条，滚动的内容不会跑到按钮底下。"""
        self._column.setContentsMargins(0, top, 0, 0)


def titled(inner: QWidget, title: str) -> QWidget:
    """一页：标题 + 内容，四周是同一种边距。"""
    page = QWidget()
    column = QVBoxLayout(page)
    column.setContentsMargins(PAGE_MARGIN, theme_module.SPACE["xl"],
                              PAGE_MARGIN, theme_module.SPACE["xl"])
    column.setSpacing(theme_module.SPACE["lg"])
    heading = QLabel(title)
    heading.setObjectName("settingsTitle")
    column.addWidget(heading)
    column.addWidget(inner, 1)
    return page


def fit_minimum_width(dialog: QWidget, nav: QWidget, pages) -> None:
    """窗口不能缩到比内容还窄，否则一行末端的开关和按钮就在窗口外面。

    平常 720 px 就够；系统字体更宽或调大了字号时，最小宽度跟着最宽的一页变大，
    但不超过屏幕。所有页面一起量，之后切换页面窗口大小不变。
    """
    widest = 0
    for page in pages:
        inner = page.widget()
        for child in (inner, *inner.findChildren(QWidget)):
            child.ensurePolished()      # 没显示过的页面还没有套上字体
        widest = max(widest, inner.minimumSizeHint().width()
                     + page.verticalScrollBar().sizeHint().width())
    needed = nav.width() + widest
    room = available_area(dialog).width() - 2 * SCREEN_MARGIN
    dialog.setMinimumWidth(max(dialog.minimumWidth(), min(needed, room)))
