"""工作台顶栏里的一位成员：肖像加名字，当前一位铺浅灰底。"""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QSizePolicy

from .. import i18n, motion, style, theme
from .portrait import FRAME_COUNT, portrait


class Member(QAbstractButton):
    HEIGHT = 34
    PAD, GAP = 8, 6
    AVATAR, AVATAR_WIDTH = 28, 34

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
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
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

    def name(self) -> str:
        """只写角色名；「译员 · 进行中」整句在提示和无障碍名称里。"""
        return i18n.tr(self.template, status="").strip(" ·:：")

    def sizeHint(self):  # noqa: N802
        text = self.fontMetrics().horizontalAdvance(self.name())
        return QSize(self.PAD + self.AVATAR_WIDTH + self.GAP + text + 2 + self.PAD, self.HEIGHT)

    minimumSizeHint = sizeHint  # noqa: N815

    def paintEvent(self, event):  # noqa: N802
        mode = style.current_theme()
        tokens = theme.tokens(mode)

        def color(key):
            return theme.qcolor(tokens[key])

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        plaque = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        if self.isEnabled() and (self.underMouse() or self.isDown()):
            p.setBrush(color("library-hover"))
            p.drawRoundedRect(plaque, 8, 8)
        if self._glow:
            p.save()
            p.setOpacity(self._glow)
            p.setBrush(color("library-field"))
            p.drawRoundedRect(plaque, 8, 8)
            p.restore()
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color("accent"), 1.5))
            p.drawRoundedRect(plaque.adjusted(1, 1, -1, -1), 7, 7)

        if not self.isEnabled():
            p.setOpacity(0.5)
        pixmap = portrait(self.role, self.AVATAR, self.devicePixelRatioF(), mode, self._frame)
        size = pixmap.deviceIndependentSize()
        inner = plaque.adjusted(self.PAD, 0, -self.PAD, 0)
        rtl = self.isRightToLeft()
        seat = QRectF(inner.right() - self.AVATAR_WIDTH if rtl else inner.left(), 0,
                      self.AVATAR_WIDTH, plaque.height())
        p.drawPixmap(QPointF(seat.center().x() - size.width() / 2,
                             seat.center().y() - size.height() / 2 + (1.0 if self.isDown() else 0.0)),
                     pixmap)
        if self.attention:
            # 有要处理的事才点一个点；颜色之外，提示和无障碍名称里写着是什么事。
            p.setPen(QPen(color("bg-library"), 1.5))
            p.setBrush(color(theme.STATUS_TONES[self.tone]))
            p.drawEllipse(QPointF(seat.left() + 3 if rtl else seat.right() - 3, 7), 4, 4)

        text = QRectF(inner)
        if rtl:
            text.setRight(seat.left() - self.GAP)
        else:
            text.setLeft(seat.right() + self.GAP)
        p.setPen(color("library-ink" if self.isChecked() else "library-ink-2"))
        label = self.fontMetrics().elidedText(self.name(), Qt.TextElideMode.ElideRight,
                                              int(text.width()) + 1)
        align = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        p.drawText(text, align | Qt.AlignmentFlag.AlignVCenter, label)
        p.end()
