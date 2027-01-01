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

    _GUIDE_KEYS = ("register", "person", "punctuation", "numbers_units",
                   "citation", "banned_words", "free_notes")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._guide_project_id = ""
        self._guide_baselines: Dict[str, str] = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        # 视口自己填的底色来自系统外观，不是 Folith 的主题：系统深色、界面浅色时整页会发黑。
        scroll.viewport().setAutoFillBackground(False)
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
        self.rules_panel.guideFieldRequested.connect(self.edit_guide)
        # 整张表单平时收起：每一栏在下面的规则列表里已经各占一行，要改时才展开。
        self.guide_host = QWidget(holder)
        self.guide_host.setObjectName("transparent")
        outer_box, box = box, QVBoxLayout(self.guide_host)
        box.setContentsMargins(0, 0, 0, 14)
        box.setSpacing(10)
        outer_box.addWidget(self.guide_host)
        outer_box.addWidget(self.rules_panel)
        outer_box.addStretch(1)
        self.guide_host.setVisible(False)
        self._scroll = scroll

        self.style_header = QHBoxLayout()
        box.addLayout(self.style_header)
        self.style_header.setSpacing(6)
        self.style_title = QLabel(i18n.tr('风格指南'))
        style_module.set_text_role(self.style_title, "section")
        self.style_header.addWidget(self.style_title)
        self.style_header.addStretch(1)
        self.import_md_button = QPushButton(i18n.tr('导入 Markdown'))
        self.import_docx_button = QPushButton(i18n.tr('导入 DOCX'))
        self.export_button = QPushButton(i18n.tr('导出 Markdown'))
        self.save_button = QPushButton(i18n.tr('保存风格指南'))
        self.close_button = QPushButton(i18n.tr('收起'))
        for button in (self.import_md_button, self.import_docx_button, self.export_button, self.close_button):
            style_module.set_button(button, "quiet", small=True)
        style_module.set_button(self.save_button, "primary", small=True)
        self.import_md_button.clicked.connect(
            lambda: self.importRequested.emit("markdown"))
        self.import_docx_button.clicked.connect(
            lambda: self.importRequested.emit("docx"))
        self.export_button.clicked.connect(self.exportRequested.emit)
        self.save_button.clicked.connect(
            lambda: self.saveRequested.emit(self.guide()))
        self.close_button.clicked.connect(self._close_guide)
        for button in (self.import_md_button, self.import_docx_button,
                       self.export_button, self.close_button, self.save_button):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.style_header.addWidget(button)

        self.hint = QLabel(i18n.tr('项目风格指南会用于新任务的翻译与审校；每项都可留空。'))
        self.hint.setWordWrap(True)
        self.hint.setProperty("role", "muted")
        box.addWidget(self.hint)

        line = QFrame()
        line.setObjectName("hairline")
        line.setFixedHeight(1)
        box.addWidget(line)

        form = QGridLayout()
        box.addLayout(form)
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
        self.warning = QLabel("")
        self.warning.setWordWrap(True)
        self.warning.setProperty("role", "muted")
        self.warning.setVisible(False)
        box.addWidget(self.warning)

    def edit_guide(self, field: str = "") -> None:
        """展开表单，光标放到 ``field`` 这一栏。"""
        self.guide_host.setVisible(True)
        self._scroll.verticalScrollBar().setValue(0)
        self._field_widget(field or "register").setFocus()

    def _close_guide(self) -> None:
        if self._guide_changed():
            self.set_warning(i18n.tr('风格指南有未保存的修改，请先保存。'))
            return
        self.set_warning("")
        self.guide_host.setVisible(False)

    def _guide_changed(self) -> bool:
        current = self._guide_texts(self.guide())
        return any(current[key] != self._guide_baselines.get(key, "") for key in self._GUIDE_KEYS)

    def _on_rules_changed(self, message: str) -> None:
        if message:
            self.messageRequested.emit(message)
        self.rulesChanged.emit()

    def _guide_texts(self, guide: Dict[str, Any]) -> Dict[str, str]:
        return {
            "register": str(guide.get("register") or ""),
            "person": str(guide.get("person") or ""),
            "punctuation": str(guide.get("punctuation") or ""),
            "numbers_units": str(guide.get("numbers_units") or ""),
            "citation": str(guide.get("citation") or ""),
            "banned_words": "\n".join(guide.get("banned_words") or []),
            "free_notes": str(guide.get("free_notes") or ""),
        }

    def _field_widget(self, key: str):
        return {
            "register": self.register_edit,
            "person": self.person_edit,
            "punctuation": self.punctuation_edit,
            "numbers_units": self.numbers_edit,
            "citation": self.citation_edit,
            "banned_words": self.banned_edit,
            "free_notes": self.notes_edit,
        }[key]

    def _field_text(self, key: str) -> str:
        widget = self._field_widget(key)
        if isinstance(widget, QPlainTextEdit):
            return widget.toPlainText()
        return widget.text()

    def _set_field_text(self, key: str, text: str) -> None:
        widget = self._field_widget(key)
        if isinstance(widget, QPlainTextEdit):
            if widget.toPlainText() != text:
                widget.setPlainText(text)
        elif widget.text() != text:
            widget.setText(text)

    def apply_project(self, project_id: str, detail: Any) -> None:
        project_id = str(project_id or "")
        detail = detail if isinstance(detail, dict) else {}
        incoming = detail.get("style_guide") or {}
        if not self._guide_project_id or project_id != self._guide_project_id:
            self._guide_project_id = project_id
            self.guide_host.setVisible(False)
            self.load(incoming)
        else:
            self._merge_guide_on_reload(incoming)
        self.rules_panel.set_project_state(project_id, detail)

    def _merge_guide_on_reload(self, value: Any) -> None:
        """同项目重载：保留用户改过的字段，其余字段照常更新。"""
        guide = _style.normalize_style_guide(value)
        texts = self._guide_texts(guide)
        current = self._guide_texts(self.guide())
        for key, new_text in texts.items():
            if current[key] == self._guide_baselines.get(key, ""):
                self._set_field_text(key, new_text)
        self._guide_baselines = dict(texts)
        self.rules_panel.set_style_guide(guide)

    def clear_project(self) -> None:
        self._guide_project_id = ""
        self.guide_host.setVisible(False)
        self.rules_panel.clear_project()

    def has_unsaved_changes(self) -> bool:
        """表单字段有未保存改动，或候选措辞框有没确认的改动。

        按保存后的写法比较：禁用词用逗号分隔、行尾多空格，都不算改动。
        """
        if self._guide_changed():
            return True
        return self.rules_panel.has_unsaved_changes()

    def discard_unsaved_changes(self) -> None:
        for key in self._GUIDE_KEYS:
            self._set_field_text(key, self._guide_baselines.get(key, ""))
        self._close_guide()
        self.rules_panel.discard_unsaved_changes()

    def set_style_guide(self, value: Any) -> None:
        guide = _style.normalize_style_guide(value)
        self._guide_baselines = self._guide_texts(guide)
        self.rules_panel.set_style_guide(guide)

    def load(self, value: Any) -> None:
        guide = _style.normalize_style_guide(value)
        for key, text in self._guide_texts(guide).items():
            self._set_field_text(key, text)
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
        if message:
            self.guide_host.setVisible(True)
