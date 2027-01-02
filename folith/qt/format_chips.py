"""文件格式的选择：一排小块，选中是「对勾 + 格式色」，没选是白底细边。

译前准备、补充导出和设置里的默认交付共用。颜色只从 ``format-*`` token 取，按格式固定，
不随强调色变；选没选中不只靠颜色，前面还有对勾。
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from . import style as style_module
from . import theme as theme_module


class FormatChip(style_module.CheckBox):
    """一个格式。它就是复选框：空格切换、``isChecked`` / ``toggled`` / 读屏都照旧，只换了画法。"""

    HEIGHT = 26
    PAD = theme_module.SPACE["sm"] + 2
    MARK = 10
    GAP = theme_module.SPACE["xs"]

    def __init__(self, text: str, fmt: str = "", parent: QWidget | None = None, *,
                 tone: str = "") -> None:
        super().__init__(text, parent)
        self.setObjectName("formatChip")
        self._tone = tone or style_module.format_tone(fmt or text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # macOS 的样式给复选框留了一圈「看不见的边」，布局按那圈边排会让小块互相压住。
        self.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect, True)

    def tone(self) -> str:
        """颜色家族（``format-<tone>-*``）。"""
        return self._tone

    def _font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(theme_module.FONT_SIZES["label"])
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        text = QFontMetrics(self._font()).horizontalAdvance(self.text())
        return QSize(self.PAD * 2 + self.MARK + self.GAP + text + 1, self.HEIGHT)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return self.sizeHint()

    def hitButton(self, position) -> bool:  # noqa: N802 - Qt 命名
        return self.rect().contains(position)      # 整块都能点，不只是左边的记号

    def colours(self) -> tuple[str, str, str]:
        """当前状态的（底色, 文字, 记号）token 名。"""
        if not self.isEnabled():
            return "", "disabled-ink", "disabled-ink"
        if self.isChecked():
            return f"format-{self._tone}-soft", f"format-{self._tone}-ink", f"format-{self._tone}-ink"
        lively = self.underMouse() or self.isDown()
        return "library-raise", "library-ink" if lively else "library-ink-2", ""

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        fill, ink, mark = self.colours()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        radius = theme_module.RADIUS["sm"]
        if fill:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme_module.qcolor(tokens[fill]))
            painter.drawRoundedRect(rect, radius, radius)
            if self.isChecked():
                edge = theme_module.qcolor(tokens[ink])
                edge.setAlphaF(.55 if self.isDown() else (.42 if self.underMouse() else .32))
            else:
                edge = theme_module.qcolor(tokens[
                    "border-strong" if self.underMouse() or self.isDown() else "border-subtle"])
            painter.setPen(QPen(edge, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), radius, radius)
        else:       # 选不了的：虚线轮廓 + 禁用横杠，不靠颜色就能与未选区分
            painter.setPen(QPen(theme_module.qcolor(tokens["border-subtle"]), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), radius, radius)

        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        left = self.width() - self.PAD - self.MARK if rtl else self.PAD
        middle = self.height() / 2
        colour = theme_module.qcolor(tokens[mark or ink])
        if not self.isEnabled():
            painter.setPen(QPen(colour, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(left + 1.5, middle), QPointF(left + self.MARK - 1.5, middle))
        elif self.isChecked():
            pen = QPen(colour, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                       Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline([QPointF(left + .8, middle + .3), QPointF(left + 3.8, middle + 3.2),
                                  QPointF(left + 9.2, middle - 3.2)])
        painter.setPen(theme_module.qcolor(tokens[ink]))
        painter.setFont(self._font())
        if self.isEnabled() and not self.isChecked():
            # 没选时前面没有记号，文字居中；宽度不变，勾选时旁边的小块不会挪动。
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), self.text())
        else:
            start = self.PAD if rtl else self.PAD + self.MARK + self.GAP
            room = QRectF(start, 0, self.width() - self.PAD * 2 - self.MARK - self.GAP, self.height())
            side = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
            painter.drawText(room, int(side | Qt.AlignmentFlag.AlignAbsolute
                                       | Qt.AlignmentFlag.AlignVCenter), self.text())
        if self.hasFocus():
            painter.setPen(QPen(theme_module.qcolor(tokens["accent"]), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), radius - 1, radius - 1)
        painter.end()


class ChipRow(QWidget):
    """一行里的几个格式，靠右端排（放在 :class:`folith.qt.components.FormRow` 的右侧）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(theme_module.SPACE["xs"] + 2)

    def add(self, chip: QWidget) -> QWidget:
        self._row.addWidget(chip)
        return chip

    def clear(self) -> None:
        while self._row.count():
            widget = self._row.takeAt(0).widget()
            if widget is not None:
                widget.hide()       # 先藏，再脱离父级（见 segment_assist._clear）
                widget.setParent(None)
                widget.deleteLater()
