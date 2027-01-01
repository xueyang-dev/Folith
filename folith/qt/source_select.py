"""在任何一行的原文上按住拖动，就能选中文字。

原文只有当前行由可选中的浮层显示，其它行是表格画出来的字。以前在别的行上拖动会被当成
「多选几行」，要先点一下、再拖一次才选得中。这里接住第一次拖动：按下时照旧切到这一行，
拖动开始后把选区交给浮层。单击、Shift / Ctrl 点选和从别的列拖动都不受影响。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QTableView

from . import workbench_grid

SOURCE_COLUMN = 1


class SourceDragSelect(QObject):
    def __init__(self, table: QTableView, view) -> None:
        super().__init__(table)
        self._table, self._view = table, view
        self._row = -1
        self._local = self._pressed = QPoint()
        self._anchor = -1
        table.viewport().setMouseTracking(True)
        table.viewport().installEventFilter(self)

    def _text_rect(self, row: int):
        cell = self._table.visualRect(self._table.model().index(row, SOURCE_COLUMN))
        return workbench_grid.text_rect(cell, SOURCE_COLUMN, self._table.isRightToLeft()).toRect()

    def eventFilter(self, _watched, event) -> bool:  # noqa: N802 - Qt 命名
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress:
            self._press(event)
        elif kind == QEvent.Type.MouseMove:
            if not event.buttons():
                self._row = self._anchor = -1
                self._point(event.position().toPoint())
            elif self._row >= 0 and event.buttons() & Qt.MouseButton.LeftButton:
                return self._drag(event.position().toPoint())
        elif kind == QEvent.Type.MouseButtonRelease and self._row >= 0:
            dragged = self._anchor >= 0
            self._row = self._anchor = -1
            if dragged:
                self._view.setFocus(Qt.FocusReason.MouseFocusReason)
        elif kind == QEvent.Type.Leave:
            self._table.viewport().unsetCursor()
        return False

    def _point(self, point: QPoint) -> None:
        index = self._table.indexAt(point)
        if index.isValid() and index.column() == SOURCE_COLUMN:
            self._table.viewport().setCursor(Qt.CursorShape.IBeamCursor)
        else:
            self._table.viewport().unsetCursor()

    def _press(self, event) -> None:
        self._row = self._anchor = -1
        if event.button() != Qt.MouseButton.LeftButton or event.modifiers():
            return
        point = event.position().toPoint()
        index = self._table.indexAt(point)
        if index.isValid() and index.column() == SOURCE_COLUMN:
            self._row, self._pressed = index.row(), point
            self._local = point - self._text_rect(index.row()).topLeft()

    def _drag(self, point: QPoint) -> bool:
        """选区交给浮层；``True`` 表示这次移动不再给表格（它会当成多选行）。"""
        view = self._view
        if self._anchor < 0:
            if (point - self._pressed).manhattanLength() < QApplication.startDragDistance():
                return True
            current = self._table.currentIndex()
            text = str(self._table.model().index(self._row, SOURCE_COLUMN).data() or "")
            if current.row() != self._row or view.isHidden() or view.toPlainText() != text:
                self._row = -1        # 这一行没能打开（例如正在保存上一段）：照旧
                return False
            self._anchor = view.cursorForPosition(self._local).position()
        cursor = view.textCursor()
        cursor.setPosition(self._anchor)
        cursor.setPosition(view.cursorForPosition(
            view.viewport().mapFromGlobal(self._table.viewport().mapToGlobal(point))
        ).position(), QTextCursor.MoveMode.KeepAnchor)
        view.setTextCursor(cursor)
        return True
