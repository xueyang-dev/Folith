"""One fixed, accessible seat on the shared table."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QSizePolicy

from .. import i18n, motion, style, theme
from .portrait import FRAME_COUNT, portrait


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

    def _set_action(self, value):
        frame = min(FRAME_COUNT - 1, int(value * FRAME_COUNT))
        if frame != self._frame:
            self._frame = frame
            self.update()

    def _finish_action(self):
        if self._frame != 0:
            self._frame = 0
            self.update()

    def play_action(self):
        """Clicked and toggled may fire together. Play just one signature gesture."""
        if self._motion.running("action") or not self.isVisible():
            return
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

    def hideEvent(self, event):  # noqa: N802
        self._motion.stop_all(finalize=True)
        self._finish_action()
        super().hideEvent(event)

    def closeEvent(self, event):  # noqa: N802
        self._motion.stop_all(finalize=True)
        self._finish_action()
        super().closeEvent(event)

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
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        rtl = self.isRightToLeft()
        plaque = QRectF(4, 4, w - 8, h - 8)
        if self.underMouse() or self.isDown():
            p.setBrush(color("bg-selected" if self.isDown() else "bg-hover"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(plaque, 8, 8)
        if self._glow:
            p.save()
            p.setOpacity(self._glow)
            p.setBrush(color("accent-soft"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(plaque, 8, 8)
            p.restore()
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color("accent"), 1.5))
            p.drawRoundedRect(plaque, 8, 8)
        if self.role != "details":
            p.fillRect(w - 1 if rtl else 0, 13, 1, h - 26, color("border-divider"))

        avatar_h = max(24, min(32, int(plaque.height()) - 6))
        pixmap = portrait(self.role, avatar_h, self.devicePixelRatioF(), mode, self._frame)
        pw = pixmap.deviceIndependentSize().width()
        ph = pixmap.deviceIndependentSize().height()
        avatar_x = (plaque.right() - 10 - pw) if rtl else (plaque.left() + 10)
        avatar_y = plaque.center().y() - ph / 2.0 + (1.0 if self.isDown() else 0.0)
        p.drawPixmap(QPointF(avatar_x, avatar_y), pixmap)

        has_bar = self.role == "translate" and bool(self.fraction)
        y_shift = -2.0 if has_bar else 0.0
        dot_x = (avatar_x - 10) if rtl else (avatar_x + pw + 10)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color(theme.STATUS_TONES[self.tone]))
        p.drawEllipse(QPointF(dot_x, plaque.center().y() + y_shift), 3.0, 3.0)

        if rtl:
            text_left = plaque.left() + 10
            text_right = dot_x - 8
        else:
            text_left = dot_x + 8
            text_right = plaque.right() - 10
        text_rect = QRectF(text_left, plaque.top(), max(0.0, text_right - text_left), plaque.height())
        ink = theme.STATUS_TONES[self.tone] if self.attention else "text-primary"
        p.setPen(color("accent" if self.isChecked() else ink))
        label = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, int(text_rect.width()))
        align = (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter
        p.drawText(text_rect.translated(0, y_shift), align, label)

        if has_bar and text_rect.width() > 16:
            bar_y = plaque.bottom() - 5
            p.fillRect(QRectF(text_rect.left(), bar_y, text_rect.width(), 2), color("border-subtle"))
            length = text_rect.width() * self.fraction
            bx = text_rect.right() - length if rtl else text_rect.left()
            p.fillRect(QRectF(bx, bar_y, length, 2), color("accent"))
        p.end()
