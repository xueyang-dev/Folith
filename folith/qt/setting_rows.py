"""设置行右端的小控件：没有框的下拉、语言之间的箭头。

行和分组本身是 :class:`folith.qt.components.FormRow` / ``FormGroup``；译前准备和设置窗口共用。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import QWidget

from . import icons
from . import theme as theme_module
from .library_controls import TextPicker


class RowPicker(TextPicker):
    """「简体中文 ⌄」：宽度跟着当前这一项走，箭头贴着右边线。

    可编辑时（目标语言、识别语言可以直接输入）文字是一个没有框的输入框，箭头仍由下拉框画。
    """

    MAX = 260

    def __init__(self, parent: QWidget | None = None, *, editable: bool = False,
                 maximum: int = MAX, floor: int = 48) -> None:
        """``floor``：一行里挤不下时最多省略到这么宽（内容更短就按内容）。"""
        super().__init__(parent)
        self._maximum = int(maximum)
        self._floor = int(floor)
        if editable:
            self.setEditable(True)
            self.setInsertPolicy(self.InsertPolicy.NoInsert)
            edit = self.lineEdit()
            edit.textChanged.connect(lambda _text: self.updateGeometry())
            self._align()

    def _align(self) -> None:
        if self.isEditable():
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            # 输入框在自己的边上还留了几像素（光标的位置）：收回来，文字和旁边不可编辑的
            # 下拉同一条基线、离箭头一样远。
            self.lineEdit().setTextMargins(*((-1, 2, 0, 0) if rtl else (0, 2, -4, 0)))
            self.lineEdit().setAlignment(
                (Qt.AlignmentFlag.AlignLeft if rtl else Qt.AlignmentFlag.AlignRight)
                | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange:
            self._align()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        text = self.fontMetrics().horizontalAdvance(self.currentText())
        extra = 6 if self.isEditable() else 2
        return QSize(max(48, min(self._maximum, text + self.GAP + self.ARROW + extra)),
                     theme_module.CONTROL["sm"])

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        hint = self.sizeHint()
        return QSize(min(hint.width(), self._floor), hint.height())


class DirectionArrow(icons.IconLabel):
    """「原文 → 译文」之间的箭头，从右到左的界面里指向左边。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("arrow-right", 14, "library-ink-3", parent=parent)
        self._turn()

    def _turn(self) -> None:
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        self.set_icon("arrow-left" if rtl else "arrow-right", "library-ink-3")

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange:
            self._turn()
