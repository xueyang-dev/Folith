"""Compact left column for the setup stage (C8 / #521).

At 1280×800 and 1366×768 the cover must not eat the whole left column: the
setup page should fit without scrolling for the common case.  This subclass
keeps the document preview and facts, then shows the current run estimate
and output count alongside them.
"""
from __future__ import annotations

from PySide6.QtWidgets import QLabel

from . import i18n, style, theme as theme_module
from .doc_overview import DocumentOverview


class CompactOverview(DocumentOverview):
    """The same overview with a small cover, tuned for a short viewport."""

    COVER_W, COVER_H = 120, 156

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        column = self.layout()
        column.setSpacing(theme_module.SPACE["xs"])

        position = column.count() - 1  # Above the trailing stretch.
        column.insertSpacing(position, theme_module.SPACE["md"])
        column.insertWidget(position + 1, style.SectionLabel(i18n.tr('运行前摘要')))
        self.mode_label = QLabel()
        self.mode_label.setObjectName("rowTitle")
        column.insertWidget(position + 2, self.mode_label)
        self.estimate_label = QLabel()
        self.steps_label = QLabel()
        self.outputs_label = QLabel()
        for offset, label in enumerate((self.estimate_label, self.steps_label, self.outputs_label), 3):
            label.setObjectName("hint")
            label.setWordWrap(True)
            column.insertWidget(position + offset, label)
        self.estimate_label.hide()
