"""Language codes decorate the choices without becoming part of the saved text."""
from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QFont, QIcon, QIconEngine, QPainter, QPixmap

from folith.ocr_language import OCR_LANGUAGE_REGISTRY, try_resolve_ocr_language

from . import icons, style, theme
from .setting_rows import RowPicker

_SIDE = 22
_GAP = 6


class _LanguageBadge(QIconEngine):
    def __init__(self, code: str):
        super().__init__()
        self.code = code

    def clone(self):
        return _LanguageBadge(self.code)

    def paint(self, painter, rect, mode, state):
        tokens = theme.tokens(style.current_theme())
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.qcolor(tokens["accent-soft"]))
        painter.drawRoundedRect(QRectF(rect), 5, 5)
        font = QFont(painter.font())
        font.setPixelSize(round(rect.height() * 0.46))
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(theme.qcolor(tokens["accent"]))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.code)
        painter.restore()

    def pixmap(self, size, mode, state):
        image = QPixmap(size)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        self.paint(painter, image.rect(), mode, state)
        painter.end()
        return image


def language_code(value: str) -> str:
    """Map locale tags, native language names and single OCR packs to a two-letter code."""
    language = try_resolve_ocr_language(value)
    if language is None or language.key not in OCR_LANGUAGE_REGISTRY:
        return ""
    return language.key.partition("-")[0].upper()


def _badge(value: str) -> QIcon:
    code = language_code(value)
    return icons.engine_icon(_LanguageBadge(code)) if code else QIcon()


def _fit_menu(box) -> None:
    # Qt's popup measurement can omit the icon or use the width of a short current value.
    metrics = box.fontMetrics()
    width = max((metrics.horizontalAdvance(box.itemText(i)) for i in range(box.count())), default=0)
    box.view().setMinimumWidth(width + _SIDE + _GAP + 2 * theme.SPACE["lg"])


class LanguageComboBox(style.ComboBox):
    """Document languages, including editable targets and automatic detection."""

    def __init__(self):
        super().__init__()
        self.setIconSize(QSize(_SIDE, _SIDE))

    def add_language(self, label: str, value: str) -> None:
        self.addItem(_badge(value), label, value)

    def showPopup(self) -> None:  # noqa: N802
        _fit_menu(self)
        super().showPopup()

    def initStyleOption(self, option) -> None:  # noqa: N802
        super().initStyleOption(option)
        if self.isEditable():
            # The native currentIndex can still point to the previous language after typing.
            option.currentIcon = self.itemIcon(self.findText(self.currentText()))


class LanguageRowPicker(RowPicker):
    """Compact, trailing-aligned settings picker with the same decorated popup."""

    LEADING = _SIDE + _GAP

    def __init__(self, *, editable=False):
        super().__init__(editable=editable)
        self.setIconSize(QSize(_SIDE, _SIDE))

    def add_language(self, label: str, value: str | None = None) -> None:
        self.addItem(_badge(label if value is None else value), label, value)

    def showPopup(self) -> None:  # noqa: N802
        _fit_menu(self)
        super().showPopup()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        index = self.findText(self.currentText()) if self.isEditable() else self.currentIndex()
        icon = self.itemIcon(index)
        if icon.isNull():
            return
        x = self.width() - _SIDE if self.isRightToLeft() else 0
        painter = QPainter(self)
        icon.paint(painter, QRect(x, (self.height() - _SIDE) // 2, _SIDE, _SIDE))
        painter.end()
