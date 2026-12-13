"""One fixed, accessible seat on the shared table."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QAbstractButton, QSizePolicy

from .. import i18n, motion, style, theme
from .portrait import portrait


class Member(QAbstractButton):
    def __init__(self, role, template, parent):
        super().__init__(parent)
        self.role = role
        self.template = template
        self.attention = False
        self.fraction = 0.0
        self._glow = 0.0
        self._motion = motion.Motion(self)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_SIZES["body"])
        font.setWeight(QFont.Weight.Medium)
        self.setFont(font)
        self.toggled.connect(self._select)

    def nextCheckState(self):  # noqa: N802
        # Selection follows the actual page, including a vetoed draft save.
        pass

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def _select(self, checked):
        self._motion.animate("selection", self._glow, float(checked),
                             self._set_glow, kind="select")

    def _set_glow(self, value):
        self._glow = value
        self.update()

    def present(self, status, *, attention=False, fraction=0.0):
        text = i18n.tr(self.template, status=status)
        if (text, attention, fraction) == (self.text(), self.attention, self.fraction):
            return
        self.attention, self.fraction = attention, fraction
        self.setText(text)
        self.setAccessibleName(text)
        self.setToolTip(text)
        self.update()

    def enterEvent(self, event):  # noqa: N802
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event):  # noqa: N802
        mode = style.current_theme()
        tokens = theme.tokens(mode)

        def color(key):
            return theme.qcolor(tokens[key])

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        mid = w / 2
        size = h - 44
        if self._glow:
            halo = QRadialGradient(mid, size * .65, size * .85)
            light = color("accent")
            light.setAlphaF(.24 * self._glow)
            halo.setColorAt(0, light)
            light.setAlpha(0)
            halo.setColorAt(1, light)
            p.fillRect(0, 0, w, h - 40, halo)
        pixmap = portrait(self.role, size, self.devicePixelRatioF(), mode)
        p.drawPixmap(QPointF(mid - pixmap.deviceIndependentSize().width() / 2,
                             6 if self.isDown() else 4), pixmap)
        width = min(w - 12, self.fontMetrics().horizontalAdvance(self.text()) + 28)
        plaque = QRectF(mid - width / 2, h - 37, width, 27)
        p.setBrush(color("bg-surface"))
        active = self.isChecked() or self.hasFocus() or self.underMouse()
        p.setPen(QPen(color("accent" if active else "control-border"),
                      2 if self.isChecked() else 1))
        p.drawRoundedRect(plaque, 6, 6)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color("accent"), 1.5))
            p.drawRoundedRect(plaque.adjusted(-3, -3, 3, 3), 9, 9)
        p.setPen(color("warning" if self.attention else
                       "accent" if self.isChecked() else "text-primary"))
        label = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                              max(0, width - 12))
        p.drawText(plaque, Qt.AlignmentFlag.AlignCenter, label)
        # Each button owns just its part of the contiguous, mirrored track.
        length = round(w * self.fraction)
        if length:
            p.fillRect(w - length if self.isRightToLeft() else 0, h - 3, length, 3,
                       color("success" if self.fraction == 1 else "accent"))
        if self.attention:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color("warning"))
            p.drawEllipse(QPointF(mid, h - 3.5), 3.5, 3.5)
        p.end()
