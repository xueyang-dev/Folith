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
        self.tone = "idle"
        self.fraction = 0.0
        self._glow = 0.0
        self._frame = 0
        self._initialized = False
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
        self.clicked.connect(self.play_action)

    def nextCheckState(self):  # noqa: N802
        # Selection follows the actual page, including a vetoed draft save.
        pass

    @property
    def attention(self):
        return self.tone in ("attention", "error")

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            seats = [m for m in self.parentWidget().members.values() if m.isEnabled()]
            step = 1 if (event.key() == Qt.Key.Key_Right) != self.isRightToLeft() else -1
            seats[(seats.index(self) + step) % len(seats)].setFocus(Qt.FocusReason.TabFocusReason)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def _select(self, checked):
        self._motion.animate("selection", self._glow, float(checked),
                             self._set_glow, kind="select")
        if checked:
            self.play_action()

    def _set_glow(self, value):
        self._glow = value
        self.update()

    _ACTION_STEPS = (1, 2, 2, 3, 0)

    def _set_action(self, value):
        index = min(len(self._ACTION_STEPS) - 1, max(0, int(value * len(self._ACTION_STEPS))))
        frame = self._ACTION_STEPS[index]
        if frame != self._frame:
            self._frame = frame
            self.update()

    def _finish_action(self):
        if self._frame != 0:
            self._frame = 0
            self.update()

    def play_action(self):
        """Play one interruptible 4-frame signature action and settle cleanly on idle frame 0."""
        self._motion.animate("action", 0.0, 1.0, self._set_action,
                             kind="studio-action", finished=self._finish_action)

    def present(self, status, *, tone="idle", fraction=0.0):
        text = i18n.tr(self.template, status=status)
        if (text, tone, fraction) == (self.text(), self.tone, self.fraction):
            return
        real_update = self._initialized and status not in ("—", "")
        self.tone, self.fraction = tone, fraction
        self.setText(text)
        self.setAccessibleName(text)
        self.setToolTip(text)
        self._initialized = True
        if real_update and self.isVisible():
            self.play_action()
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
        shadow = color("text-primary")
        shadow.setAlpha(25)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow)
        p.drawEllipse(QPointF(mid, h - 43), size * .52, 3)
        pixmap = portrait(self.role, size, self.devicePixelRatioF(), mode, self._frame)
        p.drawPixmap(QPointF(mid - pixmap.deviceIndependentSize().width() / 2,
                             6 if self.isDown() else 4), pixmap)
        width = min(w - 12, self.fontMetrics().horizontalAdvance(self.text()) + 36)
        plaque = QRectF(mid - width / 2, h - 36, width, 28)
        p.setBrush(color("bg-surface"))
        active = self.isChecked() or self.hasFocus() or self.underMouse()
        p.setPen(QPen(color("accent" if active else "control-border"),
                      2 if self.isChecked() else 1))
        p.drawRoundedRect(plaque, 6, 6)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color("accent"), 1.5))
            p.drawRoundedRect(plaque.adjusted(-3, -3, 3, 3), 9, 9)
        rtl = self.isRightToLeft()
        has_bar = self.role == "translate" and bool(self.fraction)
        y_shift = -1.5 if has_bar else 0.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color(theme.STATUS_TONES[self.tone]))
        p.drawEllipse(QPointF(plaque.right() - 12 if rtl else plaque.left() + 12,
                              plaque.center().y() + y_shift), 3, 3)
        p.setPen(color("text-primary"))
        label = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                              max(0, int(width - 26)))
        p.drawText(plaque.translated(-6 if rtl else 6, y_shift), Qt.AlignmentFlag.AlignCenter, label)
        if has_bar:
            track_w = max(0.0, width - 20)
            track_x = plaque.left() + 10
            bar_y = plaque.bottom() - 5
            p.fillRect(QRectF(track_x, bar_y, track_w, 2), color("border-subtle"))
            length = track_w * self.fraction
            x = track_x + track_w - length if rtl else track_x
            p.fillRect(QRectF(x, bar_y, length, 2), color("accent"))
        p.end()
