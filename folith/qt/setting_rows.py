"""设置行右端的小控件：没有框的下拉、语言之间的箭头。

行和分组本身是 :class:`folith.qt.components.FormRow` / ``FormGroup``；译前准备和设置窗口共用。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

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
        return QSize(max(48, min(self._maximum, text + self.GAP + self.ARROW + self.LEADING + extra)),
                     theme_module.CONTROL["sm"])

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        hint = self.sizeHint()
        return QSize(min(hint.width(), self._floor + self.LEADING), hint.height())


class PickerLine(QWidget):
    """一行里的几个下拉，贴着右边线；挤的时候前面的先省略，最后一个留到最后才让。

    前面的是连接名、模型名，长短不一，省略了也认得出；最后一个是固定的几种选择，要读得全。
    交给布局的话，几个下拉平均让位，差几像素就全都带上省略号。
    """

    def __init__(self, *pickers: RowPicker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pickers = pickers
        line = QHBoxLayout(self)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(theme_module.SPACE["lg"])
        line.addStretch(1)
        for picker in pickers:
            line.addWidget(picker)

    def _shown(self) -> list[RowPicker]:
        return [picker for picker in self._pickers if not picker.isHidden()]

    def _gaps(self) -> int:
        return self.layout().spacing() * max(0, len(self._shown()) - 1)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        """按写全的宽度报；分给每个下拉的上限不影响它，拉宽后才回得来。"""
        return QSize(sum(picker.sizeHint().width() for picker in self._shown()) + self._gaps(),
                     super().sizeHint().height())

    def _share(self) -> None:
        shown = self._shown()
        if not shown:
            return
        widths = [picker.sizeHint().width() for picker in shown]
        over = sum(widths) + self._gaps() - self.width()
        names = range(len(shown) - 1)
        while over > 0:
            # 前面几个里最宽的先让，都到下限了才轮到最后一个。
            able = [i for i in names if widths[i] > shown[i].minimumSizeHint().width()]
            pick = max(able, key=widths.__getitem__) if able else len(shown) - 1
            if widths[pick] <= shown[pick].minimumSizeHint().width():
                break
            widths[pick] -= 1
            over -= 1
        for picker, width in zip(shown, widths):
            if picker.maximumWidth() != width:
                picker.setMaximumWidth(width)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:
            self._share()
        return super().event(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._share()
        self.layout().activate()


class WrappingRow(QWidget):
    """列表里的一行，高度跟着折行后的文字走。

    会折行的文字在知道宽度之前只能猜高度。行高按猜的定死，折成两行时第二行就被切掉，
    而滚动区仍按两行算总高，滚到底是一片空白。
    """

    #: 折行变了，行高跟着变了。
    heightChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._height = 0

    def settled_height(self) -> int:
        """这一行要多高；还没有排过版时是估计值。"""
        return self._height or super().sizeHint().height()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(super().sizeHint().width(), self.settled_height())

    def _settle(self) -> None:
        height = self.heightForWidth(self.width())
        if height > 0 and height != self._height:
            self._height = height
            self.setFixedHeight(height)
            self.heightChanged.emit()

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest and self.isVisible():
            self._settle()
        return super().event(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._settle()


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
