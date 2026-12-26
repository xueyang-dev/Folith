"""下拉框弹出的列表：每一项都写得全，短列表不出现滚动箭头。

Qt 按下拉框自己的宽度和当前项估算弹出列表的大小，没有算进两样东西：macOS 列表左侧
给对勾留的一列，以及样式表给列表加的边框和内边距。下拉框比列表窄时（设置行右端
只有文字的下拉就是这样），字会被切掉，两三行的列表还会多出滚动箭头。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QComboBox

#: 一行里除文字以外的宽度：对勾那一列、文字右侧的空，以及列表自己的边框和内边距。
ROW_EXTRA = 48
#: 再长的名字也只到这么宽，更长的由列表省略。
MAX_WIDTH = 560


def fit(combo: QComboBox) -> None:
    """弹出之前调用：给列表定下放得下内容的最小尺寸。"""
    view, model = combo.view(), combo.model()
    rows = [model.index(row, combo.modelColumn(), combo.rootModelIndex())
            for row in range(combo.count())]
    if not rows:
        return
    metrics = (view.fontMetrics(), combo.fontMetrics())
    text = max((m.horizontalAdvance(combo.itemText(row))
                for row in range(len(rows)) for m in metrics), default=0)
    icon = combo.iconSize().width() + 6 if any(
        not combo.itemIcon(row).isNull() for row in range(len(rows))) else 0
    room = combo.screen().availableGeometry() if combo.screen() else None
    width = min(MAX_WIDTH, text + icon + ROW_EXTRA)
    shown = rows[:max(1, combo.maxVisibleItems())]
    frame = view.height() - view.viewport().height() if view.isVisible() else 0
    height = sum(view.sizeHintForIndex(index).height() for index in shown) + max(frame, 8)
    if room is not None:
        width, height = min(width, room.width()), min(height, room.height() // 2)
    view.setTextElideMode(Qt.TextElideMode.ElideRight)
    view.setMinimumSize(width, height)


def align_end(combo: QComboBox) -> None:
    """弹出之后调用：文字靠右的下拉，列表的右边也对齐它，不往窗口外面伸。"""
    popup = combo.view().window()
    if popup is combo.window() or popup.width() <= combo.width():
        return
    rtl = combo.layoutDirection() == Qt.LayoutDirection.RightToLeft
    left = combo.mapToGlobal(QPoint(0, 0)).x()
    x = left if rtl else left + combo.width() - popup.width()
    if combo.screen():
        room = combo.screen().availableGeometry()
        x = max(room.left(), min(x, room.right() + 1 - popup.width()))
    popup.move(x, popup.y())
