"""Project style-guide editor: structured fields, import and export (#477).

Shared, platform-neutral Qt widget embedded in the project asset page.  It only
edits values and emits signals; the project page owns persistence (same pattern
as the term table) and the worker never touches task state.
"""
from __future__ import annotations

from typing import Any, Dict

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from folith import project_style as _style
from folith.qt import i18n, style as style_module
from .style_rules_panel import StyleRulesPanel


class StyleGuidePanel(QWidget):
    """Editable project-level style guide."""

    saveRequested = Signal(dict)
    importRequested = Signal(str)       # "markdown" / "docx"
    exportRequested = Signal()
    sourceRequested = Signal(str, int)
    rulesChanged = Signal()
    messageRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        outer.addWidget(scroll)
        holder = QWidget()
        holder.setObjectName("transparent")
        scroll.setWidget(holder)
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 4, 8, 8)
        box.setSpacing(10)

        self.rules_panel = StyleRulesPanel(self)
        self.rules_panel.sourceRequested.connect(self.sourceRequested)
        self.rules_panel.changed.connect(self._on_rules_changed)
        box.addWidget(self.rules_panel)

        self.style_header = QHBoxLayout()
        self.style_header.setSpacing(6)
        self.style_title = QLabel(i18n.tr('风格指南'))
        style_module.set_text_role(self.style_title, "section")
        self.style_header.addWidget(self.style_title)
        self.style_header.addStretch(1)
        self.import_md_button = QPushButton(i18n.tr('导入 Markdown'))
        self.import_docx_button = QPushButton(i18n.tr('导入 DOCX'))
        self.export_button = QPushButton(i18n.tr('导出 Markdown'))
        self.save_button = QPushButton(i18n.tr('保存风格指南'))
        for button in (self.import_md_button, self.import_docx_button, self.export_button):
            style_module.set_button(button, "quiet", small=True)
        style_module.set_button(self.save_button, "primary", small=True)
        self.import_md_button.clicked.connect(
            lambda: self.importRequested.emit("markdown"))
        self.import_docx_button.clicked.connect(
            lambda: self.importRequested.emit("docx"))
        self.export_button.clicked.connect(self.exportRequested.emit)
        self.save_button.clicked.connect(
            lambda: self.saveRequested.emit(self.guide()))
        for button in (self.import_md_button, self.import_docx_button,
                       self.export_button, self.save_button):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.style_header.addWidget(button)
        box.addLayout(self.style_header)

        self.hint = QLabel(i18n.tr('项目风格指南会用于新任务的翻译与审校；每项都可留空。'))
        self.hint.setWordWrap(True)
        self.hint.setProperty("role", "muted")
        box.addWidget(self.hint)

        line = QFrame()
        line.setObjectName("hairline")
        line.setFixedHeight(1)
        box.addWidget(line)

        form = QGridLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(26)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        self.register_edit = QLineEdit()
        self.person_edit = QLineEdit()
        self.punctuation_edit = QLineEdit()
        self.numbers_edit = QLineEdit()
        self.citation_edit = QLineEdit()
        field_cells = (
            (self.register_edit, "register", 0, 0),
            (self.person_edit, "person", 0, 2),
            (self.punctuation_edit, "punctuation", 1, 0),
            (self.numbers_edit, "numbers_units", 1, 2),
            (self.citation_edit, "citation", 2, 0),
        )
        for widget, key, row, column in field_cells:
            label = QLabel(i18n.tr(_style.STYLE_GUIDE_LABELS[key]))
            style_module.set_text_role(label, "label")
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            widget.setPlaceholderText(i18n.tr(_style.STYLE_GUIDE_LABELS[key]))
            widget.setClearButtonEnabled(True)
            form.addWidget(label, row, column)
            form.addWidget(widget, row, column + 1)
        self.banned_edit = QPlainTextEdit()
        self.banned_edit.setPlaceholderText(
            i18n.tr('每行一个禁用词，也可用逗号分隔。'))
        self.banned_edit.setFixedHeight(74)
        banned_label = QLabel(i18n.tr(_style.STYLE_GUIDE_LABELS["banned_words"]))
        style_module.set_text_role(banned_label, "label")
        banned_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.addWidget(banned_label, 3, 0)
        form.addWidget(self.banned_edit, 3, 1, 1, 3)
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText(
            i18n.tr('无法识别的内容会原样保留在这里。'))
        self.notes_edit.setFixedHeight(90)
        notes_label = QLabel(i18n.tr(_style.STYLE_GUIDE_LABELS["free_notes"]))
        style_module.set_text_role(notes_label, "label")
        notes_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.addWidget(notes_label, 4, 0)
        form.addWidget(self.notes_edit, 4, 1, 1, 3)
        box.addLayout(form)
        self.warning = QLabel("")
        self.warning.setWordWrap(True)
        self.warning.setProperty("role", "muted")
        self.warning.setVisible(False)
        box.addWidget(self.warning)
        box.addStretch(1)

    def _on_rules_changed(self, message: str) -> None:
        if message:
            self.messageRequested.emit(message)
        self.rulesChanged.emit()

    def apply_project(self, project_id: str, detail: Any) -> None:
        detail = detail if isinstance(detail, dict) else {}
        self.load(detail.get("style_guide") or {})
        self.rules_panel.set_project_state(project_id, detail)

    def clear_project(self) -> None:
        self.rules_panel.clear_project()

    def set_style_guide(self, value: Any) -> None:
        self.rules_panel.set_style_guide(_style.normalize_style_guide(value))

    def load(self, value: Any) -> None:
        guide = _style.normalize_style_guide(value)
        self.register_edit.setText(str(guide.get("register") or ""))
        self.person_edit.setText(str(guide.get("person") or ""))
        self.punctuation_edit.setText(str(guide.get("punctuation") or ""))
        self.numbers_edit.setText(str(guide.get("numbers_units") or ""))
        self.citation_edit.setText(str(guide.get("citation") or ""))
        self.banned_edit.setPlainText("\n".join(guide.get("banned_words") or []))
        self.notes_edit.setPlainText(str(guide.get("free_notes") or ""))
        self.set_warning("")
        self.set_style_guide(guide)

    def guide(self) -> Dict[str, Any]:
        return _style.normalize_style_guide({
            "register": self.register_edit.text(),
            "person": self.person_edit.text(),
            "punctuation": self.punctuation_edit.text(),
            "numbers_units": self.numbers_edit.text(),
            "citation": self.citation_edit.text(),
            "banned_words": self.banned_edit.toPlainText(),
            "free_notes": self.notes_edit.toPlainText(),
        })

    def set_warning(self, text: str) -> None:
        message = str(text or "").strip()
        self.warning.setText(message)
        self.warning.setVisible(bool(message))
