"""审校页左边的问题清单：全部条目都在列表里，内容只给看得见的几行生成。

一本书可以有上万个问题。以前每一项都先建好一行（标题、位置、来源、读屏文字），第一次打开
审校页要卡好几秒。现在列表只保存条目本身；一行写什么，到它要显示、被悬停或被读屏问到时才算
（:attr:`QueueModel.built` 记着算过哪些行）。

行数、选中位置、「第几项，共几项」、上一条 / 下一条都直接按全部条目算，不依赖哪些行画过。
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QAbstractListModel, QItemSelectionModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import QAbstractItemView, QListView

_Role = Qt.ItemDataRole
#: 两种标识分开放：审计记录只能查看和撤销，不进入人工处理的循环。
ITEM_ID_ROLE = _Role.UserRole
AUDIT_KEY_ROLE = _Role.UserRole + 1


class QueueModel(QAbstractListModel):
    def __init__(self, payload: Callable[[dict, bool], tuple[str, str]], parent=None) -> None:
        super().__init__(parent)
        self._payload = payload
        self._items: list[dict] = []
        self._ids: list[str] = []
        self._audit = False
        #: 行号 → (显示的文字, 读屏的文字)，只有被要过的行才在这里。
        self.built: dict[int, tuple[str, str]] = {}

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: B008, N802 - Qt naming
        return 0 if parent.isValid() else len(self._items)

    def data(self, index, role=_Role.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._items):
            return None
        row = index.row()
        if role == (AUDIT_KEY_ROLE if self._audit else ITEM_ID_ROLE):
            return self._ids[row]
        if role not in (_Role.DisplayRole, _Role.ToolTipRole, _Role.AccessibleTextRole):
            return None
        if row not in self.built:
            self.built[row] = self._payload(self._items[row], self._audit)
        # 一行放不下就省略：完整的话在悬停提示里，读屏读同一份。
        return self.built[row][1 if role == _Role.AccessibleTextRole else 0]

    def ids(self) -> list[str]:
        return self._ids

    def replace(self, items: list[dict], *, audit: bool) -> None:
        """换成新的清单。只插入和移走变了的那一段，没变的行留在原地，滚动位置也就不动。"""
        ids = [str(item.get("triage_record_key" if audit else "id") or "") for item in items]
        old = self._ids if audit == self._audit else []
        self.built = {}
        shortest = min(len(old), len(ids))
        head = next((at for at in range(shortest) if old[at] != ids[at]), shortest)
        tail = next((at for at in range(shortest - head) if old[-1 - at] != ids[-1 - at]),
                    shortest - head)
        if not head and not tail:
            self.beginResetModel()
            self._items, self._ids, self._audit = list(items), ids, audit
            self.endResetModel()
            return
        if len(old) - tail > head:
            self.beginRemoveRows(QModelIndex(), head, len(old) - tail - 1)
            del self._items[head:len(old) - tail], self._ids[head:len(old) - tail]
            self.endRemoveRows()
        if len(ids) - tail > head:
            self.beginInsertRows(QModelIndex(), head, len(ids) - tail - 1)
            self._items[head:head] = items[head:len(ids) - tail]
            self._ids[head:head] = ids[head:len(ids) - tail]
            self.endInsertRows()
        # 留下来的行内容也可能变了（处理说明、语言）：看得见的会重新来问。
        self._items = list(items)
        self.built = {}
        self.dataChanged.emit(self.index(0), self.index(len(ids) - 1))


class QueueRow:
    """某一行的只读视图；不为它建任何对象，只在问到时去读模型。"""

    __slots__ = ("_index",)

    def __init__(self, index: QModelIndex) -> None:
        self._index = index

    def text(self) -> str:
        return self.data(_Role.DisplayRole)

    def toolTip(self) -> str:  # noqa: N802 - Qt naming
        return self.data(_Role.ToolTipRole)

    def data(self, role):
        return self._index.data(role)


class QueueList(QListView):
    """单选的问题清单，用行号说话。"""

    currentRowChanged = Signal(int)

    def __init__(self, payload: Callable[[dict, bool], tuple[str, str]], parent=None) -> None:
        super().__init__(parent)
        self.setModel(QueueModel(payload, self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        # 每行一样高：排版不必逐行去问，也就不会逐行去生成内容。
        self.setUniformItemSizes(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        #: 正在用键盘走这张清单。打开审校页时焦点会自动落到这里，那时不画焦点框。
        self.keyboard = False

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self.keyboard = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason)
        super().focusInEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self.keyboard = True
        super().keyPressEvent(event)
        self.viewport().update()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self.keyboard = False
        super().mousePressEvent(event)
        self.viewport().update()

    def replace(self, items: list[dict], *, audit: bool = False) -> None:
        self.model().replace(items, audit=audit)

    def count(self) -> int:
        return self.model().rowCount()

    def item(self, row: int) -> QueueRow | None:
        index = self.model().index(row)
        return QueueRow(index) if index.isValid() else None

    def row_of(self, item_id: str) -> int:
        """标识所在的行；没有就是 -1。"""
        try:
            return self.model().ids().index(item_id) if item_id else -1
        except ValueError:
            return -1

    def currentRow(self) -> int:  # noqa: N802 - Qt naming
        return self.currentIndex().row()

    def currentItem(self) -> QueueRow | None:  # noqa: N802 - Qt naming
        return self.item(self.currentRow())

    def setCurrentRow(self, row: int) -> None:  # noqa: N802 - Qt naming
        self.selectionModel().setCurrentIndex(
            self.model().index(row), QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def currentChanged(self, current, previous) -> None:  # noqa: N802 - Qt naming
        super().currentChanged(current, previous)
        self.currentRowChanged.emit(current.row())
