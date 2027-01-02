"""两列排设置项，放不下就自动改成一列；以及「标题在左、小块在右」的那一行。

长语言（德语、俄语）和窄窗口里，半列放不下一个分段控件：这时整块退回一列，
而不是把控件压扁或撑出横向滚动。位置直接由控件自己算，不用 ``QGridLayout`` 反复拆装
（拆装会留下失效的布局条目，见 ``tests/qt_layout_item_wrapper_test.py``）。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme as theme_module


def _height(widget: QWidget, width: int) -> int:
    layout = widget.layout()
    if widget.hasHeightForWidth():
        height = widget.heightForWidth(width)
    elif layout is not None and layout.hasHeightForWidth():
        height = layout.heightForWidth(width)
    else:
        height = widget.sizeHint().height()
    return max(height, widget.minimumHeight(), widget.minimumSizeHint().height())


def _least(widget: QWidget) -> int:
    return max(widget.minimumWidth(), widget.minimumSizeHint().width())


class _Arranged(QWidget):
    """自己摆放子控件的容器：子控件变高、变宽、出现或隐藏时重新摆一次。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _arrange(self, width: int, *, apply: bool) -> int:
        raise NotImplementedError

    def _place(self, widget: QWidget, rect: QRect) -> None:
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            rect = QRect(self.width() - rect.x() - rect.width(), rect.y(),
                         rect.width(), rect.height())
        widget.setGeometry(rect)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt 命名
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt 命名
        return self._arrange(max(1, int(width)), apply=False)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        width = max(self.width(), self.minimumSizeHint().width())
        return QSize(width, self._arrange(width, apply=False))

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.FontChange,
                            QEvent.Type.StyleChange, QEvent.Type.LayoutDirectionChange):
            self.updateGeometry()
            self._arrange(self.width(), apply=True)
        return super().event(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._arrange(self.width(), apply=True)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._arrange(self.width(), apply=True)


class PairGrid(_Arranged):
    """按加入的顺序两两成行；``full=True`` 的占整行。隐藏的项不留空位。"""

    def __init__(self, parent: QWidget | None = None, *, gap: int = 40, row_gap: int = 14) -> None:
        super().__init__(parent)
        self._gap, self._row_gap = int(gap), int(row_gap)
        self._cells: list[tuple[QWidget, bool, object]] = []

    def add(self, widget: QWidget, *, full: bool = False, need=None) -> QWidget:
        """``need``：半列至少要多宽才摆得下（默认取控件自己的最小宽度）。"""
        widget.setParent(self)
        self._cells.append((widget, bool(full), need))
        return widget

    def cells(self) -> list[QWidget]:
        return [widget for widget, _full, _need in self._cells]

    def _shown(self):
        return [cell for cell in self._cells if not cell[0].isHidden()]

    def _wide(self, width: int) -> list[QWidget]:
        """半列放不下的那几项。"""
        half = (width - self._gap) // 2
        return [widget for widget, full, need in self._shown() if not full
                and (int(need()) if callable(need) else _least(widget)) > half]

    def columns(self, width: int | None = None) -> int:
        """这个宽度下排几列：只有一项放不下时它自己占整行，再多就全部退回一列。"""
        return 2 if len(self._wide(self.width() if width is None else width)) <= 1 else 1

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        width = max((_least(widget) for widget, _f, _n in self._shown()), default=0)
        return QSize(width, 0)

    def _arrange(self, width: int, *, apply: bool) -> int:
        columns = self.columns(width)
        alone = self._wide(width) if columns == 2 else []
        half = (width - self._gap) // 2
        rows: list[tuple[list[QWidget], int]] = []        # （这一行的控件, 每个多宽）
        waiting = False                                   # 上一行还空着右半边
        for widget, full, _need in self._shown():
            whole = full or columns == 1 or widget in alone
            if waiting and not whole:
                rows[-1][0].append(widget)
                waiting = False
                continue
            rows.append(([widget], width if whole else half))
            waiting = not whole
        y = 0
        for row, each in rows:
            height = max(_height(widget, each) for widget in row)
            if apply:
                for index, widget in enumerate(row):
                    self._place(widget, QRect(index * (half + self._gap), y, each, height))
            y += height + self._row_gap
        return max(0, y - self._row_gap)


class TitleChips(_Arranged):
    """标题在左、几个小块靠右；一行放不下时标题单独一行，小块在下面折行。"""

    GAP = theme_module.SPACE["xs"] + 3

    def __init__(self, title: QWidget, parent: QWidget | None = None, *, gap: int = GAP,
                 line: int = 0) -> None:
        """``line``：标题行至少多高（小块出现或隐藏时，下面的内容不跳动）。"""
        super().__init__(parent)
        self._gap, self._line = int(gap), int(line)
        self.title_label = title
        title.setParent(self)
        self._chips: list[QWidget] = []

    def add(self, chip: QWidget) -> QWidget:
        chip.setParent(self)
        chip.show()
        self._chips.append(chip)
        self.updateGeometry()
        return chip

    def clear(self) -> None:
        while self._chips:
            chip = self._chips.pop()
            chip.hide()       # 先藏，再脱离父级（见 segment_assist._clear）
            chip.setParent(None)
            chip.deleteLater()

    def chips(self) -> list[QWidget]:
        return list(self._chips)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        shown = [chip for chip in self._chips if not chip.isHidden()]
        return QSize(max((chip.minimumSizeHint().width() for chip in shown), default=0), 0)

    def _arrange(self, width: int, *, apply: bool) -> int:
        shown = [chip for chip in self._chips if not chip.isHidden()]
        sizes = [chip.sizeHint().boundedTo(QSize(max(1, width), 10_000)) for chip in shown]
        title = self.title_label.sizeHint()
        total = sum(size.width() for size in sizes) + self._gap * max(0, len(sizes) - 1)
        line = max([self._line, title.height(), *(size.height() for size in sizes)])
        if title.width() + theme_module.SPACE["lg"] + total <= width:
            if apply:
                self._place(self.title_label, QRect(0, 0, title.width(), line))
                x = width - total
                for chip, size in zip(shown, sizes):
                    self._place(chip, QRect(x, (line - size.height()) // 2, size.width(), size.height()))
                    x += size.width() + self._gap
            return line
        if apply:
            self._place(self.title_label, QRect(0, 0, width, title.height()))
        x, y = 0, title.height() + theme_module.SPACE["sm"]
        for chip, size in zip(shown, sizes):
            if x and x + size.width() > width:
                x, y = 0, y + size.height() + self._gap
            if apply:
                self._place(chip, QRect(x, y, size.width(), size.height()))
            x += size.width() + self._gap
        return y + (sizes[-1].height() if sizes else 0)
