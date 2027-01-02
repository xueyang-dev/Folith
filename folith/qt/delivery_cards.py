"""主要成品的卡片：左边一张文件缩略图，右边是名称、一句说明和可选的格式。

「译文」「双语对照」并排各占一半；「保留原格式」只有 Word / PDF 原文才有，占整行，
格式放在末端。缩略图和交付页是同一种画法（:func:`folith.qt.file_tiles.paint_thumbnail`）。
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from . import components, file_tiles
from . import style as style_module
from . import theme as theme_module
from .flow_layout import FlowRow
from .prepare_entries import paint_tile


class OutputPreview(QWidget):
    """缩略图：没选任何格式时淡一些，这份原文做不出来时更淡。"""

    WIDTH = 40
    HEIGHT = 50

    def __init__(self, pattern: str, fmt: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pattern = pattern
        self._fmt = fmt
        self._active = False
        self._available = True
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_visual(self, pattern: str, fmt: str, *, active: bool, available: bool) -> None:
        state = (pattern, fmt, bool(active), bool(available))
        if state != (self._pattern, self._fmt, self._active, self._available):
            self._pattern, self._fmt, self._active, self._available = state
            self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self._available:
            painter.setOpacity(0.38)
        elif not self._active:
            painter.setOpacity(0.6)
        file_tiles.paint_thumbnail(
            painter, QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0),
            self._pattern, self._fmt, broken=False)
        painter.end()


class FileCard(QWidget):
    """一种成品。``wide``：占整行，格式排在末端而不是名称下面。"""

    def __init__(self, title: str, hint: str, pattern: str, fmt: str, *, wide: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sp = theme_module.SPACE
        row = QHBoxLayout(self)
        row.setContentsMargins(sp["md"] + 2, sp["md"], sp["md"], sp["md"])
        row.setSpacing(sp["md"] + 2)
        self.preview = OutputPreview(pattern, fmt)
        row.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignVCenter)
        column = QVBoxLayout()
        row.addLayout(column, 1)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(sp["xxs"])
        if wide:
            column.addStretch(1)       # 只有名称的一行：和右边的格式对齐在中间
        self.title_label = components.RowLabel(title)
        style_module.set_text_role(self.title_label, "name")
        self.title_label.setWordWrap(True)
        column.addWidget(self.title_label)
        self.hint_label = components.RowLabel(hint)
        self.hint_label.setObjectName("rowHint")
        self.hint_label.setWordWrap(True)
        column.addWidget(self.hint_label)
        self.hint_label.setVisible(bool(hint))
        self._chips = QWidget()
        FlowRow(self._chips, spacing=sp["xs"] + 2, fill=False)
        if wide:
            row.addWidget(self._chips, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            column.addSpacing(sp["xs"])
            column.addWidget(self._chips)
        column.addStretch(1)

    def add(self, chip: QWidget) -> QWidget:
        self._chips.layout().addWidget(chip)
        return chip

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        paint_tile(self)
