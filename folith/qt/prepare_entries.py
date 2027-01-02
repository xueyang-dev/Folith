"""「翻译模式」标题右边的两个小入口：翻译风格、术语库。

它们常用但不是每次都要改，所以只占一个图标和一行字：图标、名称、现在的取值。没设过是
灰色，设过了图标和取值变成强调色。点开后内容出现在标题下面的一块浅底里（:class:`EntrySection`），
再点一次收起；同一时间只开一个，由使用方安排。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QVBoxLayout, QWidget

from . import icons
from . import style as style_module
from . import theme as theme_module


class HeaderEntry(QAbstractButton):
    """「图标 名称 取值」：按下是展开，再按是收起。"""

    ICON = 16
    GAP = theme_module.SPACE["xs"] + 2
    #: 只留焦点框的位置：最后一个入口的文字才和下面卡片的末端对齐。
    PAD = 2
    HEIGHT = 28
    #: 取值再长也只占这么宽，全文在悬停提示里。
    MAX_VALUE = 168

    def __init__(self, title: str, icon: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(title)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._icon = icon
        self._value = ""
        self._active = False
        self._tip = ""
        self.set_value("")

    def value(self) -> str:
        return self._value

    def is_active(self) -> bool:
        """设过了吗（颜色之外，取值文字本身也不同）。"""
        return self._active

    def set_value(self, value: str, *, active: bool = False) -> None:
        self._value, self._active = str(value or ""), bool(active)
        self._describe()
        self.updateGeometry()
        self.update()

    def set_hint(self, text: str) -> None:
        self._tip = str(text or "")
        self._describe()

    def _describe(self) -> None:
        self.setToolTip("\n".join(part for part in (self._value, self._tip) if part))
        self.setAccessibleName(" · ".join(part for part in (self.text(), self._value) if part))
        self.setAccessibleDescription(self._tip)

    def _fonts(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(theme_module.FONT_SIZES["body"])
        return font

    def _widths(self) -> tuple[int, int]:
        metrics = QFontMetrics(self._fonts())
        return (metrics.horizontalAdvance(self.text()) + 1,
                min(self.MAX_VALUE, metrics.horizontalAdvance(self._value) + 1) if self._value else 0)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        title, value = self._widths()
        return QSize(2 * self.PAD + self.ICON + self.GAP + title + (self.GAP + value if value else 0),
                     self.HEIGHT)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        title, value = self._widths()
        return QSize(self.sizeHint().width() - value + min(value, 40), self.HEIGHT)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return True
        return super().event(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        colour = theme_module.qcolor
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        lively = self.isEnabled() and self.underMouse()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        radius = theme_module.RADIUS["sm"]
        if self.hasFocus():
            painter.setPen(QPen(colour(tokens["accent"]), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, radius, radius)

        def place(x: int, width: int) -> QRect:
            return QRect(self.width() - x - width if rtl else x, 0, width, self.height())

        icon = place(self.PAD, self.ICON)
        icon.setHeight(self.ICON)
        icon.moveTop((self.height() - self.ICON) // 2)
        icons.icon(self._icon, self.ICON, "accent" if self._active or self.isChecked() else "library-ink-2").paint(painter, icon)
        painter.setFont(self._fonts())
        side = int((Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)
                   | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter)
        title, _value = self._widths()
        x = self.PAD + self.ICON + self.GAP
        painter.setPen(colour(tokens["accent" if self.isChecked() else "library-ink" if lively else "library-ink-2"]))
        painter.drawText(place(x, title), side, self.text())
        x += title + self.GAP
        room = self.width() - self.PAD - x
        if self._value and room > 0:
            painter.setPen(colour(tokens["accent" if self._active else "library-ink-3"]))
            painter.drawText(place(x, room), side, QFontMetrics(self._fonts()).elidedText(
                self._value, Qt.TextElideMode.ElideRight, room))
        painter.end()


class EntrySection(QWidget):
    """入口展开后的内容：一块浅底。取值接口与 ``setup_panel.DisclosureSection`` 相同。"""

    toggled = Signal(bool)

    def __init__(self, title: str, icon: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        #: 入口按钮由使用方放到标题那一行，不在这块内容里。
        self.button = HeaderEntry(title, icon)
        self.body = self
        self.body_layout = QVBoxLayout(self)
        pad = theme_module.SPACE["md"] + 2
        self.body_layout.setContentsMargins(pad, pad, pad, pad)
        self.body_layout.setSpacing(theme_module.SPACE["sm"])
        self.setVisible(False)
        self.button.toggled.connect(self._sync)

    def _sync(self, opened: bool) -> None:
        self.setVisible(bool(opened))
        self.toggled.emit(bool(opened))

    def is_expanded(self) -> bool:
        return self.button.isChecked()

    def summary(self) -> str:
        return self.button.value()

    def set_summary(self, text: str, *, active: bool = False) -> None:
        self.button.set_value(text, active=active)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        paint_tile(self)


def paint_tile(widget: QWidget) -> None:
    """内容区里的一块浅底（成品卡和抽屉同一种）。"""
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(theme_module.qcolor(
        theme_module.tokens(style_module.current_theme())["library-tile"]))
    radius = theme_module.RADIUS["md"] + 1
    painter.drawRoundedRect(QRectF(widget.rect()), radius, radius)
    painter.end()
