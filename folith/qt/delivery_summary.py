"""Shared compact summary for delivery contents (C8 / #521, #759).

Both the setup stage and the delivery stage describe *the same outputs*.
This module owns the one widget that renders a file breakdown such as
"3 个文件 · DOCX ×2 · XLSX ×1" so the two places look and behave identically,
on both platforms and in both themes.  No business logic lives here: callers
pass a plain summary string.  Delivery presets were removed in #759; the row
shows only that file summary.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel

from . import icons, theme


class DeliverySummaryRow(QFrame):
    """One line: package icon + file breakdown + optional chevron."""

    def __init__(self, parent=None, *, chevron: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("deliverySummaryRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self)
        row.setContentsMargins(theme.SPACE["md"], theme.SPACE["xs"],
                               theme.SPACE["md"], theme.SPACE["xs"])
        row.setSpacing(theme.SPACE["sm"])
        self.icon = icons.IconLabel("package", 16, "text-muted", parent=self)
        self.detail = QLabel("")
        self.detail.setObjectName("rowValue")
        self.detail.setWordWrap(True)
        self.detail.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.chevron = icons.IconLabel("chevron-down", 13, "text-muted", parent=self)
        self.chevron.setVisible(chevron)
        row.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.detail, 1, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.chevron, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_detail(self, detail: str) -> None:
        """Show the file summary only (#759)."""
        text = str(detail or "")
        self.detail.setText(text)
        self.setToolTip(text)
        self.setAccessibleName(text)

    def expand(self, opened: bool) -> None:
        self.chevron.set_icon("chevron-up" if opened else "chevron-down", "text-muted")
