"""分体按钮：左边直接做最常用的那件事，右边的箭头打开菜单，里面是同一件事的其他做法。"""
from __future__ import annotations

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QHBoxLayout, QMenu, QPushButton, QWidget

from . import components, icons
from . import style as style_module


def mirror_halves(owner: QWidget, halves) -> None:
    """从右往左的界面里两半互换位置，圆角也跟着换边。"""
    mirrored = "true" if owner.isRightToLeft() else "false"
    for button in halves:
        if button.property("mirrored") != mirrored:
            button.setProperty("mirrored", mirrored)
            style_module.repolish(button)


class SplitButton(QWidget):
    """``main`` 和 ``arrow`` 是两个真按钮：各有自己的焦点、提示和无障碍名称。"""

    def __init__(self, text: str, icon: str, *, menu_name: str, kind: str = "primary",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon_name = icon
        self._kind = ""
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.main = style_module.ElideButton(text, self)
        self.main.setProperty("split", "main")
        self.arrow = QPushButton(self)
        self.arrow.setProperty("split", "menu")
        self.arrow.setAccessibleName(menu_name)
        self.arrow.setToolTip(menu_name)
        self.menu = QMenu(self.arrow)
        self.arrow.setMenu(self.menu)
        components.enable_menu_enter(self.arrow)
        row.addWidget(self.main)
        row.addWidget(self.arrow)
        self.set_kind(kind)
        self._mirror()

    def add_action(self, icon: str, text: str):
        return self.menu.addAction(icons.icon(icon, 16, "text-secondary"), text)

    def set_kind(self, kind: str) -> None:
        if kind == self._kind:
            return
        self._kind = kind
        for button, name, size in ((self.main, self._icon_name, 16), (self.arrow, "chevron-down", 13)):
            style_module.set_button(button, kind, large=True)
            style_module.set_button_icon(button, name, size)

    def kind(self) -> str:
        return self._kind

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange:
            self._mirror()

    def _mirror(self) -> None:
        mirror_halves(self, (self.main, self.arrow))
