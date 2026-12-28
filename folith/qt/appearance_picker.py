"""Three-way appearance switch shared by General and the welcome wizard."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QFont, QPainter, QPen
from PySide6.QtWidgets import QApplication, QHBoxLayout, QRadioButton, QWidget

from . import i18n, icons, motion, style, theme

_MODES = (theme.FOLLOW_SYSTEM, "light", "dark")
_WIDTH = 52
_INSET = 3


class _Option(QRadioButton):
    def __init__(self, key: str, picker: AppearancePicker):
        super().__init__(picker)
        self.key = key
        self.picker = picker
        self._dragging = False
        self._start = 0.0
        self.setFixedSize(_WIDTH, theme.CONTROL["lg"] - 2 * _INSET)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        label = i18n.tr(theme.label(key))
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.clicked.connect(lambda: picker.pick(key))

    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._start = event.position().x()
        self._dragging = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        distance = abs(event.position().x() - self._start)
        if self.isDown() and (self._dragging or distance >= QApplication.startDragDistance()):
            self._dragging = True
            self.picker.drag(self.x() + event.position().x())
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging:
            self._dragging = False
            self.setDown(False)
            self.picker.drag(self.x() + event.position().x())
            key = _MODES[round(self.picker.position)]
            self.picker.button(key).setFocus(Qt.FocusReason.MouseFocusReason)
            self.picker.pick(key)
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        active = round(self.picker.position) == _MODES.index(self.key)
        ink = "text-on-accent" if active else "accent" if self.underMouse() else "text-secondary"
        painter = QPainter(self)
        if self.key == theme.FOLLOW_SYSTEM:
            font = QFont(self.font())
            font.setPixelSize(theme.FONT_SIZES["label"])
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(theme.qcolor(theme.tokens(style.current_theme())[ink]))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Auto")
        else:
            icon = "sun" if self.key == "light" else "moon"
            painter.drawPixmap((self.width() - 18) // 2, (self.height() - 18) // 2,
                               icons.pixmap(icon, 18, ink, dpr=self.devicePixelRatioF()))
        painter.end()


class AppearancePicker(QWidget):
    changed = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(_WIDTH * len(_MODES) + 2 * _INSET, theme.CONTROL["lg"])
        self.setAccessibleName(i18n.tr('外观'))
        self._motion = motion.Motion(self)
        self.position = 0.0
        self._value = _MODES[0]
        row = QHBoxLayout(self)
        row.setContentsMargins(_INSET, _INSET, _INSET, _INSET)
        row.setSpacing(0)
        self._buttons = {key: _Option(key, self) for key in _MODES}
        for button in self._buttons.values():
            row.addWidget(button)
        self.button(self._value).setChecked(True)

    def button(self, key: str) -> QRadioButton:
        return self._buttons[key]

    def value(self) -> str:
        return self._value

    def set_value(self, key: str) -> None:
        self._value = key
        self.button(key).setChecked(True)
        target = float(_MODES.index(key))
        if self.isVisible():
            self._motion.animate("thumb", self.position, target, self._move, kind="select")
        else:
            self._motion.stop("thumb")
            self._move(target)

    def pick(self, key: str) -> None:
        previous = self._value
        self.set_value(key)
        if key != previous:
            self.changed.emit(key)

    def drag(self, x: float) -> None:
        self._motion.stop("thumb")
        if self.isRightToLeft():
            x = self.width() - x
        self._move(max(0.0, min(2.0, (x - _INSET) / _WIDTH - 0.5)))

    def _move(self, position: float) -> None:
        self.position = position
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        tokens = theme.tokens(style.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        focus = any(button.hasFocus() for button in self._buttons.values())
        painter.setPen(QPen(theme.qcolor(tokens["accent" if focus else "border-subtle"]), 1))
        painter.setBrush(theme.qcolor(tokens["bg-surface-sunken"]))
        painter.drawRoundedRect(track, track.height() / 2, track.height() / 2)
        index = 2 - self.position if self.isRightToLeft() else self.position
        thumb = QRectF(_INSET + index * _WIDTH, _INSET, _WIDTH, self.height() - 2 * _INSET)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.qcolor(tokens["accent-fill"]))
        painter.drawRoundedRect(thumb, thumb.height() / 2, thumb.height() / 2)
        painter.end()
