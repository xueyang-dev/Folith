"""任务库页用的小控件：只有文字的下拉、视图切换、表格行、拖放时的描边、骨架屏。"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QStyle, QToolButton, QWidget

from . import combo_popup, components, i18n, icons
from . import setting_style
from . import style as style_module
from . import theme as theme_module


class LeadLabel(style_module.ElideLabel):
    """省略标签，按**界面**方向贴起始边，不按文字方向。

    ``QLabel`` 会按内容猜方向：中文界面里的阿拉伯语书名、阿拉伯语界面里的英文书名，
    都会跑到另一头去，内容区就不再只有一条边线。
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, mode=Qt.TextElideMode.ElideRight, parent=parent)
        self._align()

    def _align(self) -> None:
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        self.setAlignment((Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)
                          | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange:
            self._align()


class GridPage(QWidget):
    """封面网格的底：自己铺满内容区的底色，滚动时 Qt 只搬已有的画面，不用整屏重画。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.fillRect(event.rect(), theme_module.qcolor(
            theme_module.tokens(style_module.current_theme())["bg-library"]))
        painter.end()


class TextPicker(style_module.ComboBox):
    """「最近更新 ⌄」：没有框的下拉。弹出的列表、键盘和数据接口都还是普通下拉框。"""

    ARROW = setting_style.PICKER_ARROW
    GAP = setting_style.PICKER_GAP
    LEADING = 0  # Space for a leading decoration, such as a language code.

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("libraryPicker")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.currentIndexChanged.connect(lambda _index: self.updateGeometry())

    def showPopup(self) -> None:  # noqa: N802 - Qt 命名
        super().showPopup()
        combo_popup.align_end(self)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        # 按当前这一项的宽度，不按最长的一项：右端的箭头才贴着右边线。
        text = self.fontMetrics().horizontalAdvance(self.currentText())
        return QSize(min(220, text + self.GAP + self.ARROW + 2), theme_module.CONTROL["sm"])

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(48, theme_module.CONTROL["sm"])

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        lively = self.underMouse() or self.hasFocus()
        token = ("library-ink" if lively else "library-ink-2") if self.isEnabled() else "disabled-ink"
        width, height = self.width(), self.height()
        arrow_x = 0 if rtl else width - self.ARROW
        icons.icon("chevron-down", self.ARROW, token).paint(
            painter, QRect(arrow_x, (height - self.ARROW) // 2 + 1, self.ARROW, self.ARROW))
        room = max(0, width - self.ARROW - self.GAP - self.LEADING)
        rect = QRect(self.ARROW + self.GAP if rtl else self.LEADING, 0, room, height)
        if not self.isEditable():      # 可编辑时文字由输入框自己画
            painter.setPen(theme_module.qcolor(tokens[token]))
            text = self.fontMetrics().elidedText(self.currentText(), Qt.TextElideMode.ElideRight, room)
            side = Qt.AlignmentFlag.AlignLeft if rtl else Qt.AlignmentFlag.AlignRight
            painter.drawText(rect, int(side | Qt.AlignmentFlag.AlignAbsolute
                                       | Qt.AlignmentFlag.AlignVCenter), text)
        if self.hasFocus():
            # 焦点只画一条下划线：加框会让右端看起来不在线上。
            painter.fillRect(QRectF(rect.x(), height - 3, room, 1.5),
                             theme_module.qcolor(tokens["accent"]))
        painter.end()


class ViewToggle(QToolButton):
    """卡片 ⇄ 表格：一个图标按钮，图标是「切过去会看到的样子」。"""

    changed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("libraryTool")
        self.setIconSize(QSize(17, 17))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._value = "cards"
        self.clicked.connect(self._flip)
        self._sync()

    def value(self) -> str:
        return self._value

    def set_value(self, value: str) -> None:
        self._value = value if value in ("cards", "table") else "cards"
        self._sync()

    def _flip(self) -> None:
        self.set_value("table" if self._value == "cards" else "cards")
        self.changed.emit(self._value)

    def _sync(self) -> None:
        cards = self._value == "cards"
        label = i18n.tr('切换到表格') if cards else i18n.tr('切换到卡片')
        self.setIcon(icons.icon("list" if cards else "grid", 17, "library-ink-2"))
        self.setToolTip(label)
        self.setAccessibleName(label)


class DropFrame(QWidget):
    """文件拖到窗口上时，内容区四周的一圈描边：松开会发生什么，看颜色就知道。"""

    def __init__(self, page: QWidget) -> None:
        super().__init__(page)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._state = ""
        self.hide()
        page.installEventFilter(self)

    def set_state(self, state: str) -> None:
        """``ready`` / ``reject`` / 空。"""
        if state == self._state:
            return
        self._state = state
        if state:
            self.setGeometry(self.parentWidget().rect())
            self.raise_()
        self.setVisible(bool(state))
        self.update()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if event.type() == QEvent.Type.Resize and self.isVisible():
            self.setGeometry(watched.rect())
        return super().eventFilter(watched, event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        ink = theme_module.qcolor(tokens["danger" if self._state == "reject" else "accent"])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(ink, 2))
        wash = theme_module.qcolor(tokens["danger" if self._state == "reject" else "accent"])
        wash.setAlphaF(0.05)
        painter.setBrush(wash)
        inset = theme_module.SPACE["sm"]
        radius = theme_module.RADIUS["md"]
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(inset, inset, -inset, -inset), radius, radius)
        painter.end()


class TableRows(style_module.RowDelegate):
    """表格的一行：整行悬停、整行选中，状态的颜色选中后也不变，行间一条细线。

    自己写字是为了让文字正好落在内容区的左边线上（Qt 的单元格会再多缩进几像素）。
    """

    def __init__(self, table, pad: int) -> None:
        super().__init__(table)
        self._pad = pad

    def paint(self, painter, option, index) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        rect = option.rect
        painter.save()
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(rect, theme_module.qcolor(tokens["bg-selected"]))
        elif index.row() == self._hover_row:
            painter.fillRect(rect, theme_module.qcolor(tokens["library-hover"]))
        painter.fillRect(QRect(rect.x(), rect.bottom(), rect.width(), 1),
                         theme_module.qcolor(tokens["library-line"]))
        font = index.data(Qt.ItemDataRole.FontRole)
        painter.setFont(option.font if font is None else font.resolve(option.font))
        brush = index.data(Qt.ItemDataRole.ForegroundRole)
        painter.setPen(brush.color() if brush is not None else theme_module.qcolor(tokens["library-ink"]))
        room = rect.adjusted(self._pad, 0, -self._pad, 0)
        text = painter.fontMetrics().elidedText(str(index.data() or ""), Qt.TextElideMode.ElideRight,
                                                room.width())
        side = QStyle.visualAlignment(option.direction,
                                      Qt.AlignmentFlag(index.data(Qt.ItemDataRole.TextAlignmentRole)))
        painter.drawText(room, int(side | Qt.AlignmentFlag.AlignAbsolute), text)
        painter.restore()


class LibrarySkeleton(components.SkeletonView):
    """首次载入时的占位：和真正的页面同一个网格，内容到了位置不跳。"""

    def __init__(self, page, *, accessible_name: str) -> None:
        super().__init__((), None, accessible_name=accessible_name,
                         accessible_description=accessible_name)
        self._page = page

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme_module.qcolor(tokens["bg-library"]))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setOpacity(max(0.0, min(1.0, self._pulse)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.block_colour())
        for rect, radius in self._page.skeleton_blocks():
            painter.drawRoundedRect(rect, radius, radius)
        painter.end()

    def block_colour(self):
        return theme_module.qcolor(theme_module.tokens(style_module.current_theme())["library-field"])
