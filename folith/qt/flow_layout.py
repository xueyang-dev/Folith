"""放得下就排成一行、放不下就折行的横向布局。

按钮行（操作台、交付页、审校页、分段筛选）共用同一条规则：长语言（俄语、西语）
或窄栏里，一行按钮不该把整页的最小宽度撑到窗口装不下。``QLayout`` 没有现成的
折行版式，所以这里自绘一份，宽度只在真的有控件扩展时才分配多余空间。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QSizePolicy, QWidget, QWidgetItem

from . import theme as theme_module


def _expands(item) -> bool:
    widget = item.widget()
    if widget is None:
        return False
    return widget.sizePolicy().horizontalPolicy() in (
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding,
        QSizePolicy.Policy.Ignored)


def _width_bounds(item) -> tuple[int, int]:
    """控件的 ``(最小宽度, 最大宽度)``；``QWIDGETSIZE_MAX`` 表示没设上限。"""
    return item.minimumSize().width(), item.maximumSize().width()


def _preferred_width(hint: int, minimum: int, maximum: int) -> int:
    """``sizeHint`` 夹进控件自己的 maximumWidth / minimumWidth 之后的宽度。

    ``QLayout`` 的契约是：控件放不下时可以省略、可以折行，但**不能比它自己声明的
    maximumWidth 更宽**。之前这里直接用 ``sizeHint``，而 ``setMaximumWidth`` 只作用
    在控件上、不改变 ``sizeHint``：顶栏那个「继续处理 N 个必须处理的问题」按钮
    sizeHint 328、上限 240，于是拿到 328 的槽位、文字被裁成两头都缺一截——省略号
    也没机会出现（``ElideButton`` 要拿到最终宽度才会省略）。
    """
    if maximum >= 0:
        hint = min(hint, maximum)
    # minimumWidth 比 maximumWidth 还大是调用方的矛盾设置：以上限为准，别把行撑破。
    if minimum <= maximum:
        hint = max(hint, minimum)
    return hint


class FlowRow(QLayout):
    """一行控件：放得下就排成一行、铺满宽度；放不下就按顺序折到下一行，每行同样铺满。

    操作台（段落检查器）的按钮行用它：长语言（俄语）或窄栏里不再把按钮挤出可见区域，
    最小宽度只是最宽的那一个按钮。多出来的宽度分给横向可扩展的控件，都不可扩展时平分。

    ``fill=False`` 时不铺满：每个控件保持自己的宽度，多出来的空间留在右边。
    交付页和审校页那排操作按钮用它——它们各有各的措辞，铺满会让按钮一样宽、读起来像表格。
    """

    def __init__(self, parent: QWidget | None = None, spacing: int | None = None,
                 *, fill: bool = True) -> None:
        super().__init__(parent)
        items = self._items = []
        self.destroyed.connect(lambda *_: items.clear())
        self._fill = bool(fill)
        self._height_cache: dict[int, int] = {}
        self._watched_parent: QWidget | None = None
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(theme_module.SPACE["xs"] if spacing is None else spacing)

    # QLayout plumbing
    def addWidget(self, widget: QWidget) -> None:  # noqa: N802 - Qt naming
        # FlowRow stores and releases its own items. The C++ addWidget()
        # creates an item PySide treats as C++-owned, even for a Python layout.
        self.addChildWidget(widget)
        self.addItem(QWidgetItem(widget))
        self.invalidate()

    def addItem(self, item) -> None:  # noqa: N802 - Qt naming
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802 - Qt naming
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802 - Qt naming
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802 - Qt naming
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt naming
        return True

    def _sync_parent_filter(self) -> None:
        parent = self.parentWidget()
        if parent is self._watched_parent:
            return
        if self._watched_parent is not None:
            try:
                self._watched_parent.removeEventFilter(self)
            except RuntimeError:
                pass
        self._watched_parent = parent
        self._height_cache.clear()
        if parent is not None:
            parent.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt naming
        if watched is self._watched_parent and event.type() in (
                QEvent.Type.LayoutRequest, QEvent.Type.FontChange,
                QEvent.Type.StyleChange, QEvent.Type.LanguageChange,
                QEvent.Type.LayoutDirectionChange):
            self._height_cache.clear()
        return False

    def invalidate(self) -> None:  # noqa: N802 - Qt naming
        cache = getattr(self, "_height_cache", None)
        if cache is not None:
            cache.clear()
        super().invalidate()

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt naming
        width = int(width)
        self._sync_parent_filter()
        cache = getattr(self, "_height_cache", None)
        if cache is not None:
            cached = cache.get(width)
            if cached is not None:
                return cached
        height = self._arrange(QRect(0, 0, width, 0), apply=False)
        if cache is not None:
            if len(cache) >= 32:
                cache.clear()
            cache[width] = height
        return height

    def setGeometry(self, rect) -> None:  # noqa: N802 - Qt naming
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def _visible(self) -> list:
        return [item for item in self._items if not item.isEmpty()]

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        self._sync_parent_filter()
        items = self._visible()
        width = self.spacing() * max(0, len(items) - 1)
        height = 0
        for item in items:
            hint = item.sizeHint()
            width += _preferred_width(hint.width(), *_width_bounds(item))
            height = max(height, hint.height())
        margins = self.contentsMargins()
        return QSize(width + margins.left() + margins.right(), height + margins.top() + margins.bottom())

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt naming
        self._sync_parent_filter()
        items = self._visible()
        # 最小宽度取每个控件**自己声明**的下限（``minimumSizeHint`` / ``minimumWidth``），
        # 而不是 ``sizeHint``：可省略的控件（``ElideButton`` 等）与设置了
        # ``maximumWidth`` 的控件本来就能在窄窗里收窄；按 sizeHint 报最小值会让
        # 整栏（乃至整个窗口）拒绝缩到 980 这类窄宽度。排版仍按 ``sizeHint``
        # 分配宽度（见 ``_preferred_width``），放不下就折行，不会因此硬裁文字。
        width = max((item.minimumSize().width() for item in items), default=0)
        height = max((item.sizeHint().height() for item in items), default=0)
        margins = self.contentsMargins()
        return QSize(width + margins.left() + margins.right(), height + margins.top() + margins.bottom())

    def _arrange(self, rect, *, apply: bool) -> int:
        self._sync_parent_filter()
        margins = self.contentsMargins()
        inner = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        space = self.spacing()
        rows: list[list] = []
        row: list = []
        used = 0
        # Reuse each item's metrics for wrapping, row height and placement.
        # Qt may invalidate the layout after a widget resizes, so retain the
        # metrics only for this pass.
        for item in self._visible():
            hint = item.sizeHint()
            minimum, maximum = _width_bounds(item)
            width = _preferred_width(hint.width(), minimum, maximum)
            if row and used + space + width > inner.width():
                rows.append(row)
                row, used = [], 0
            used += (space if row else 0) + width
            row.append((item, width, hint.height(), maximum))
        if row:
            rows.append(row)
        y = inner.y()
        parent = self.parentWidget()
        rtl = parent is not None and parent.layoutDirection() == Qt.LayoutDirection.RightToLeft
        for items in rows:
            height = max(item_height for _, _, item_height, _ in items)
            if apply:
                extra = max(0, inner.width() - sum(width for _, width, _, _ in items)
                            - space * (len(items) - 1))
                grows = [_expands(item) for item, _, _, _ in items] if self._fill else [False] * len(items)
                if self._fill and not any(grows):
                    grows = [True] * len(items)
                grow_count = grows.count(True)
                share, remainder = divmod(extra, grow_count) if grow_count else (0, 0)
                x = inner.x()
                for (item, width, _, maximum), grow in zip(items, grows):
                    if grow:
                        width += share + (1 if remainder > 0 else 0)
                        remainder = max(0, remainder - 1)
                    width = min(width, maximum, inner.width())
                    left = inner.right() - (x - inner.x()) - width + 1 if rtl else x
                    item.setGeometry(QRect(left, y, width, height))
                    x += width + space
            y += height + space
        return max(0, y - space - inner.y()) + margins.top() + margins.bottom()
