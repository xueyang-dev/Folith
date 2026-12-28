"""Editing widgets for contextual translation variants (#976).

The dialog keeps one editor per display mode: :class:`VariantTable` edits the
per-variant cues/sense/rationale for 「按语境分译」, :class:`UnifiedEditor`
picks one preferred translation for 「统一译名」, and
:class:`RejectedAlternativesEditor` keeps excluded alternatives.  None of them
reads or writes task state; the dialog emits the fields on save.
"""
from __future__ import annotations

import math
import re

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QFont, QTextOption
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)
from shiboken6 import isValid as _is_valid

from . import i18n, icons, style as style_module
from .flow_layout import FlowRow

_RTL_RE = re.compile(r"[\u0590-\u08ff\u202b-\u202e\ufb1d-\ufdff\ufe70-\ufefe]")


def looks_rtl(text: str) -> bool:
    return bool(_RTL_RE.search(str(text or "")))


def _repolish_tree(widget: QWidget) -> None:
    style_module.repolish(widget)
    for child in widget.findChildren(QWidget):
        style_module.repolish(child)


class AutoTextEdit(QPlainTextEdit):
    """A wrapping, borderless field that grows with its text (no clipped names)."""

    def __init__(self, text: str = "", placeholder: str = "",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptField")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTabChangesFocus(True)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(5)
        self._min_height = 20
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect, False)
        if placeholder:
            self.setPlaceholderText(placeholder)
        self._fitting = False
        self.set_value(text)
        self.document().contentsChanged.connect(self._fit_height)
        self.textChanged.connect(self._update_direction)

    def set_value(self, text: str) -> None:
        self.blockSignals(True)
        self.setPlainText(str(text or ""))
        self.blockSignals(False)
        self._update_direction()
        self._fit_height()

    def value(self) -> str:
        return self.toPlainText().strip()

    def _update_direction(self) -> None:
        wanted = (Qt.LayoutDirection.RightToLeft if looks_rtl(self.toPlainText())
                  else Qt.LayoutDirection.LeftToRight)
        if self.layoutDirection() != wanted:
            self.setLayoutDirection(wanted)
        option = self.document().defaultTextOption()
        if (option.textDirection() != wanted
                or option.alignment() != Qt.AlignmentFlag.AlignLeft):
            option.setTextDirection(wanted)
            option.setAlignment(Qt.AlignmentFlag.AlignLeft)
            self.document().setDefaultTextOption(option)
        self._fit_height()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._fit_height()

    def set_editing_appearance(self, editing: bool) -> None:
        """Keep the same text padding in editing and non-editing rows."""
        self._min_height = 20
        self.document().setDocumentMargin(5)
        self._fit_height()

    def _fit_height(self, *_args) -> None:
        if self._fitting:
            return
        self._fitting = True
        try:
            document = self.document()
            document.setTextWidth(max(20, self.viewport().width()))
            content = 0.0
            block = document.begin()
            while block.isValid():
                layout = block.layout()
                height = layout.boundingRect().height() if layout is not None else 0.0
                if height <= 0:
                    height = float(self.fontMetrics().lineSpacing())
                content += height
                block = block.next()
            if content <= 0:
                content = float(self.fontMetrics().lineSpacing())
            margin = int(document.documentMargin())
            wanted = max(self._min_height,
                         int(math.ceil(content)) + 2 * margin)
            if self.height() != wanted:
                self.setFixedHeight(wanted)
        finally:
            self._fitting = False


class CueChip(QFrame):
    removeRequested = Signal(str)

    def __init__(self, cue: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptCue")
        self.cue = cue
        row = QHBoxLayout(self)
        row.setContentsMargins(7, 1, 3, 1)
        row.setSpacing(2)
        label = QLabel(cue, self)
        label.setObjectName("conceptCueLabel")
        label.setWordWrap(True)
        label.setMaximumWidth(260)
        label.setTextFormat(Qt.TextFormat.PlainText)
        if looks_rtl(cue):
            label.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        row.addWidget(label)
        remove = QToolButton(self)
        self.remove_button = remove
        remove.setObjectName("conceptCueRemove")
        remove.setIcon(icons.icon("x", 10, "text-muted"))
        remove.setIconSize(QSize(10, 10))
        remove.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        name = i18n.tr("删除线索「{v0}」", v0=cue)
        remove.setAccessibleName(name)
        remove.setToolTip(name)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.clicked.connect(lambda _checked=False: self.removeRequested.emit(self.cue))
        row.addWidget(remove)
        self._layout = row
        self.set_editing(False)

    def set_editing(self, editing: bool) -> None:
        self.remove_button.setVisible(bool(editing))
        self._layout.setContentsMargins(7, 1, 3 if editing else 7, 1)


class CueEditor(QWidget):
    """A wrapped row of removable cue chips plus an inline add field."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptCueEditor")
        self._cues: list[str] = []
        self._flow = FlowRow(self, spacing=4, fill=False)
        self._flow.setContentsMargins(0, 0, 0, 0)
        self.input = QLineEdit(self)
        self.input.setObjectName("conceptCueInput")
        self.input.setPlaceholderText(i18n.tr("填一个原文里的词"))
        self.input.setMaxLength(80)
        self.input.setAccessibleName(i18n.tr("填一个原文里的词"))
        self.input.returnPressed.connect(self.commit)
        self.input.installEventFilter(self)
        self.add_button = QPushButton(i18n.tr("添加"), self)
        self.add_button.setObjectName("conceptAddText")
        style_module.set_button(self.add_button, "plain", small=True)
        self.add_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.add_button.clicked.connect(lambda _checked=False: self.commit())
        self._editing = True
        self._rebuild()

    def cues(self) -> list[str]:
        return list(self._cues)

    def set_cues(self, cues, *, emit: bool = False) -> None:
        values = []
        for cue in cues or []:
            text = str(cue or "").strip()
            if text and text not in values:
                values.append(text)
        self._cues = values
        self._rebuild()
        if emit:
            self.changed.emit()

    def commit(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        if text not in self._cues:
            self._cues.append(text)
        self.input.clear()
        self._rebuild()
        self.input.setFocus()
        self.changed.emit()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt naming
        if (watched is self.input and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Backspace and not self.input.text()
                and self._cues):
            self._cues.pop()
            self._rebuild()
            self.input.setFocus()
            self.changed.emit()
            return True
        return super().eventFilter(watched, event)

    def _rebuild(self) -> None:
        while self._flow.count():
            item = self._flow.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None and widget not in (self.input, self.add_button):
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        for cue in self._cues:
            chip = CueChip(cue, self)
            chip.set_editing(self._editing)
            chip.removeRequested.connect(self._remove)
            self._flow.addWidget(chip)
        self._flow.addWidget(self.input)
        self._flow.addWidget(self.add_button)
        self.input.setVisible(self._editing)
        self.add_button.setVisible(self._editing)
        self._flow.invalidate()
        self.updateGeometry()

    def set_editing(self, editing: bool) -> None:
        editing = bool(editing)
        self._editing = editing
        self.input.setVisible(editing)
        self.add_button.setVisible(editing)
        for chip in self.findChildren(CueChip):
            chip.set_editing(editing)
        self._flow.invalidate()
        self.updateGeometry()

    def _remove(self, cue: str) -> None:
        if cue in self._cues:
            self._cues.remove(cue)
            self._rebuild()
            self.changed.emit()


class _FocusFrame(QFrame):
    """QFrame that is active while a field has focus or the pointer is on it."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._active = None
        self._focused = False
        self._hovered = False
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

    def _watch_focus(self) -> None:
        for child in self.findChildren(QWidget):
            child.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt naming
        if event.type() == QEvent.Type.FocusIn:
            self._focused = True
            self._apply_active(True)
        elif event.type() == QEvent.Type.FocusOut:
            QTimer.singleShot(0, self, self._refresh_focus)
        return super().eventFilter(watched, event)

    def _refresh_focus(self) -> None:
        if not _is_valid(self):
            return
        focus = QApplication.focusWidget()
        self._focused = bool(focus is not None
                             and (focus is self or self.isAncestorOf(focus)))
        self._apply_active(self._focused or self._hovered)

    def _under_mouse(self) -> bool:
        widget = QApplication.widgetAt(QCursor.pos())
        return bool(widget is not None
                    and (widget is self or self.isAncestorOf(widget)))

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._hovered = True
        self._apply_active(self._focused or self._hovered)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._hovered = self._under_mouse()
        self._apply_active(self._focused or self._hovered)
        QTimer.singleShot(0, self, self._recheck_hover)
        super().leaveEvent(event)

    def _recheck_hover(self) -> None:
        if not _is_valid(self):
            return
        hovered = self._under_mouse()
        if hovered != self._hovered:
            self._hovered = hovered
            self._apply_active(self._focused or self._hovered)

    def set_active(self, active: bool) -> None:
        active = bool(active)
        self._focused = active
        self._hovered = active
        self._apply_active(active)

    def _apply_active(self, active: bool) -> None:
        active = bool(active)
        if self._active == active:
            return
        self._active = active
        self.setProperty("active", "true" if active else "false")
        _repolish_tree(self)
        self._on_active_changed(active)

    def _on_active_changed(self, active: bool) -> None:
        pass


class RejectedRow(_FocusFrame):
    removeRequested = Signal(object)
    changed = Signal()

    def __init__(self, data: dict | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptRejectedRow")
        data = data if isinstance(data, dict) else {}
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(3)
        self.target = QLineEdit(str(data.get("target") or ""), self)
        self.target.setObjectName("conceptRejectedTarget")
        self.target.setPlaceholderText(i18n.tr("不用的译名"))
        self.target.setMaxLength(300)
        self.target.setAccessibleName(i18n.tr("不用的译名"))
        font = QFont(self.target.font())
        font.setStrikeOut(True)
        self.target.setFont(font)
        self.reason = QLineEdit(str(data.get("reason") or ""), self)
        self.reason.setObjectName("conceptRejectedReason")
        self.reason.setPlaceholderText(i18n.tr("原因"))
        self.reason.setAccessibleName(i18n.tr("原因"))
        self.reason.setMaxLength(240)
        remove = QToolButton(self)
        self.remove_button = remove
        remove.setObjectName("conceptRejectedRemove")
        remove.setIcon(icons.icon("x", 11, "text-secondary"))
        remove.setIconSize(QSize(11, 11))
        remove.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        remove.setFixedSize(18, 18)
        remove.clicked.connect(lambda _checked=False: self.removeRequested.emit(self))
        row.addWidget(self.target, 0)
        row.addWidget(self.reason, 0)
        row.addWidget(remove, 0)
        self.target.textChanged.connect(self._edited)
        self.reason.textChanged.connect(self._edited)
        self._fit_widths()
        self._refresh_remove_name()

    def _fit_widths(self) -> None:
        for field, placeholder_min, maximum in (
                (self.target, 76, 260), (self.reason, 60, 220)):
            text = field.text() or field.placeholderText()
            width = field.fontMetrics().horizontalAdvance(text) + 18
            field.setFixedWidth(max(placeholder_min, min(maximum, width)))

    def _refresh_remove_name(self) -> None:
        name = i18n.tr("删除排除的译名「{v0}」", v0=self.target.text().strip())
        self.remove_button.setAccessibleName(name)
        self.remove_button.setToolTip(name)

    def _edited(self, *_args) -> None:
        self._fit_widths()
        self._refresh_remove_name()
        self.changed.emit()

    def data(self) -> dict:
        return {"target": self.target.text().strip(),
                "reason": self.reason.text().strip()}


class RejectedAlternativesEditor(QWidget):
    """「不用的译名」与「添加译名」同处一条可换行的流式行。"""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None, *,
                 leading_widget: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptRejectedEditor")
        self._leading = leading_widget
        self._flow = FlowRow(self, spacing=14, fill=False)
        self._flow.setContentsMargins(10, 6, 10, 0)
        self.title = QLabel(i18n.tr("不用的译名"), self)
        self.title.setObjectName("conceptRejectedTitle")
        self.add_button = QPushButton(i18n.tr("添加"), self)
        self.add_button.setObjectName("conceptAddText")
        style_module.set_button(self.add_button, "plain", small=True)
        self.add_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.add_button.clicked.connect(lambda _checked=False: self.add_item())
        self.rows: list[RejectedRow] = []
        self._rebuild_flow()

    def _rebuild_flow(self) -> None:
        while self._flow.count():
            self._flow.takeAt(0)
        if self._leading is not None:
            self._flow.addWidget(self._leading)
        self._flow.addWidget(self.title)
        for row in self.rows:
            row._fit_widths()
            self._flow.addWidget(row)
        self._flow.addWidget(self.add_button)
        self._flow.invalidate()
        self.updateGeometry()

    def set_items(self, items, *, emit: bool = False) -> None:
        old_rows = list(self.rows)
        self.rows = []
        for item in items or []:
            if isinstance(item, dict) and str(item.get("target") or "").strip():
                row = RejectedRow(item, self)
                row.removeRequested.connect(self._remove)
                row.changed.connect(self.changed.emit)
                self.rows.append(row)
        self._rebuild_flow()
        for row in old_rows:
            row.hide()
            row.setParent(None)
            row.deleteLater()
        if emit:
            self.changed.emit()

    def add_item(self, data: dict | None = None) -> RejectedRow:
        row = RejectedRow(data or {}, self)
        row.removeRequested.connect(self._remove)
        row.changed.connect(self.changed.emit)
        self.rows.append(row)
        self._rebuild_flow()
        row.target.setFocus()
        self.changed.emit()
        return row

    def _remove(self, row: RejectedRow) -> None:
        if row in self.rows:
            self.rows.remove(row)
            self._rebuild_flow()
            row.hide()
            row.setParent(None)
            row.deleteLater()
            self.changed.emit()

    def items(self) -> list[dict]:
        result = []
        for row in self.rows:
            item = row.data()
            if item["target"]:
                result.append(item)
        return result


def _column_header() -> QFrame:
    frame = QFrame()
    frame.setObjectName("conceptVariantHeader")
    row = QHBoxLayout(frame)
    row.setContentsMargins(10, 0, 10, 2)
    row.setSpacing(12)

    def add(text: str, *, width: int = 0, stretch: int = 0,
            pad: int = 14) -> QLabel:
        label = QLabel(i18n.tr(text), frame)
        label.setObjectName("conceptColumnLabel")
        if pad:
            label.setContentsMargins(pad, 0, 0, 0)
        if width:
            label.setFixedWidth(width)
        if stretch:
            row.addWidget(label, stretch)
        else:
            row.addWidget(label)
        return label

    add("译名", width=178)
    add("线索：原文里出现这些词时用它", stretch=125)
    add("含义", width=132)
    add("理由", stretch=115)
    count = add("现在用", width=52, pad=0)
    count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    spacer = QWidget()
    spacer.setFixedWidth(26)
    row.addWidget(spacer)
    return frame


class VariantRow(_FocusFrame):
    changed = Signal()
    removeRequested = Signal(object)

    def __init__(self, data: dict | None = None, *, suggested: bool = False,
                 option_counts: dict | None = None,
                 forms: list[str] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptVariantRow")
        self.setMinimumHeight(44)
        data = data if isinstance(data, dict) else {}
        self._forms = [str(form).casefold() for form in (forms or []) if str(form).strip()]
        self._option_counts = dict(option_counts or {})
        self._evidence_segments = list(data.get("evidence_segments") or [])
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(12)

        def cell() -> tuple[QFrame, QHBoxLayout]:
            frame = QFrame(self)
            frame.setObjectName("conceptCell")
            layout = QHBoxLayout(frame)
            layout.setContentsMargins(8, 0, 8, 0)
            layout.setSpacing(4)
            return frame, layout

        self.target_cell, self._target_layout = cell()
        self.target = AutoTextEdit(str(data.get("target") or ""),
                                   i18n.tr("译名"), self.target_cell)
        self.target.setAccessibleName(i18n.tr("译名"))
        self.badge = QLabel(i18n.tr("建议"), self.target_cell)
        self.badge.setObjectName("conceptSuggestionBadge")
        self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.badge.setVisible(bool(suggested))
        self._target_layout.addWidget(self.target, 1,
                                      Qt.AlignmentFlag.AlignTop)
        self.target_cell.setFixedWidth(178)

        self.cues_cell, self._cues_layout = cell()
        self.cues = CueEditor(self.cues_cell)
        self.cues.set_cues(data.get("context_cues") or [])
        self._cues_layout.addWidget(self.cues, 1, Qt.AlignmentFlag.AlignVCenter)

        self.sense_cell, self._sense_layout = cell()
        self.sense = AutoTextEdit(str(data.get("sense_label") or ""),
                                  i18n.tr("可选"), self.sense_cell)
        self.sense.setAccessibleName(i18n.tr("含义"))
        self._sense_layout.addWidget(self.sense, 1, Qt.AlignmentFlag.AlignTop)
        self.sense_cell.setFixedWidth(132)

        self.rationale_cell, self._rationale_layout = cell()
        self.rationale = AutoTextEdit(str(data.get("rationale") or ""),
                                      i18n.tr("可选"), self.rationale_cell)
        self.rationale.setAccessibleName(i18n.tr("理由"))
        self._rationale_layout.addWidget(self.rationale, 1,
                                         Qt.AlignmentFlag.AlignTop)

        self.count_label = QLabel("", self)
        self.count_label.setObjectName("conceptCountLabel")
        self.count_label.setFixedWidth(52)
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight
                                      | Qt.AlignmentFlag.AlignVCenter)

        self._remove_holder = QWidget(self)
        self._remove_holder.setObjectName("transparent")
        self._remove_holder.setFixedWidth(26)
        remove_layout = QHBoxLayout(self._remove_holder)
        remove_layout.setContentsMargins(0, 0, 0, 0)
        remove_layout.setSpacing(0)
        self.remove_button = QToolButton(self._remove_holder)
        self.remove_button.setObjectName("conceptDelete")
        self.remove_button.setIcon(icons.icon("trash", 14, "text-secondary"))
        self.remove_button.setIconSize(QSize(14, 14))
        self.remove_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.remove_button.clicked.connect(lambda _checked=False: self.removeRequested.emit(self))
        self.remove_button.setFixedWidth(26)
        remove_layout.addWidget(self.remove_button)

        row.addWidget(self.target_cell)
        row.addWidget(self.cues_cell, 125)
        row.addWidget(self.sense_cell)
        row.addWidget(self.rationale_cell, 115)
        row.addWidget(self.count_label)
        row.addWidget(self._remove_holder)
        self._cell_layouts = (
            self._target_layout, self._cues_layout,
            self._sense_layout, self._rationale_layout,
        )
        self._refresh_count()
        self._refresh_remove_name()

        self.target.textChanged.connect(self._edited)
        self.cues.changed.connect(self._edited)
        self.sense.textChanged.connect(self._edited)
        self.rationale.textChanged.connect(self._edited)
        self._watch_focus()
        self._apply_active(False)
        self._align_fields()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt naming
        if (watched in (self.target, self.sense, self.rationale)
                and event.type() == QEvent.Type.Resize):
            self._align_fields()
        if (watched in (self.target, self.target.viewport())
                and event.type() in (QEvent.Type.Resize,
                                     QEvent.Type.LayoutRequest,
                                     QEvent.Type.Move)):
            self._place_badge()
            QTimer.singleShot(0, self, self._place_badge)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._place_badge()
        QTimer.singleShot(0, self, self._place_badge)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        self._place_badge()
        QTimer.singleShot(0, self, self._place_badge)

    def _align_fields(self) -> None:
        """Centre one-line fields; line up the first lines once a field wraps."""
        fields = (self.target, self.sense, self.rationale)
        wrapped = any(
            field.height() > 2 * field.document().documentMargin()
            + 1.6 * field.fontMetrics().lineSpacing() for field in fields)
        wanted = Qt.AlignmentFlag.AlignTop if wrapped else Qt.AlignmentFlag.AlignVCenter
        for field, layout in zip(fields, (self._target_layout, self._sense_layout,
                                          self._rationale_layout)):
            if layout.itemAt(0).alignment() != wanted:
                layout.setAlignment(field, wanted)

    def _on_active_changed(self, active: bool) -> None:
        for field in (self.target, self.sense, self.rationale):
            field.set_editing_appearance(active)
        self.cues.set_editing(active)
        self.remove_button.setVisible(bool(active))
        self._relayout_after_toggle()
        self._place_badge()
        QTimer.singleShot(0, self, self._place_badge)

    def _relayout_after_toggle(self) -> None:
        self.layout().invalidate()
        for cell in (self.target_cell, self.cues_cell,
                     self.sense_cell, self.rationale_cell):
            cell.layout().invalidate()
            cell.updateGeometry()
        if self.cues.layout() is not None:
            self.cues.layout().invalidate()
        self.updateGeometry()
        parent = self.parentWidget()
        if parent is not None:
            relayout = getattr(parent, "_relayout_rows", None)
            if callable(relayout):
                relayout()
            elif parent.layout() is not None:
                parent.layout().invalidate()
                parent.layout().activate()
            ancestor = parent.parentWidget()
            for _ in range(3):
                if ancestor is None:
                    break
                if ancestor.layout() is not None:
                    ancestor.layout().invalidate()
                ancestor.updateGeometry()
                ancestor = ancestor.parentWidget()

    def _place_badge(self) -> None:
        if not _is_valid(self):
            return
        if self.badge.isHidden():
            return
        cell = self.target_cell
        if cell.width() <= 0 or self.target.width() <= 0:
            return
        self.badge.adjustSize()
        text = self.target.toPlainText()
        first_line = text.splitlines()[0] if text.splitlines() else ""
        metrics = self.target.fontMetrics()
        margin = int(self.target.document().documentMargin())
        available = max(10, self.target.viewport().width() - margin * 2)
        natural = min(available, metrics.horizontalAdvance(first_line))
        origin = self.target.viewport().mapTo(cell, QPoint(0, 0))
        x = origin.x() + margin + natural + 4
        max_x = cell.width() - self.badge.width() - 6
        x = max(origin.x() + margin, min(x, max_x))
        cursor = self.target.textCursor()
        cursor.setPosition(0)
        line_rect = self.target.cursorRect(cursor)
        line_center = origin.y() + line_rect.top() + line_rect.height() / 2.0
        y = int(round(line_center - self.badge.height() / 2.0))
        y = max(origin.y(), y)
        self.badge.move(x, y)
        self.badge.raise_()

    def _edited(self, *_args) -> None:
        self._refresh_count()
        self._refresh_remove_name()
        self._place_badge()
        self.changed.emit()

    def _refresh_count(self) -> None:
        target = self.target.value()
        count = int(self._option_counts.get(target, 0))
        self.count_label.setText(i18n.tr("{v0} 段", v0=count))

    def _refresh_remove_name(self) -> None:
        target = self.target.value()
        name = i18n.tr("删除译名「{v0}」", v0=target)
        self.remove_button.setAccessibleName(name)
        self.remove_button.setToolTip(name)

    def set_suggested(self, suggested: bool) -> None:
        self.badge.setVisible(bool(suggested))
        self._place_badge()
        QTimer.singleShot(0, self, self._place_badge)

    def data(self) -> dict:
        return {
            "target": self.target.value(),
            "context_cues": self.cues.cues(),
            "sense_label": self.sense.value(),
            "rationale": self.rationale.value(),
            "evidence_segments": list(self._evidence_segments),
        }


class VariantTable(QWidget):
    """The per-variant editor table used in 「按语境分译」 mode."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptVariantTable")
        self._forms: list[str] = []
        self._option_counts: dict[str, int] = {}
        self._suggesting = False
        self.rows: list[VariantRow] = []
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(_column_header())
        self._rows_layout = QVBoxLayout()
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(0)
        column.addLayout(self._rows_layout)
        self.add_button = QPushButton(i18n.tr("添加译名"), self)
        self.add_button.setObjectName("conceptAddVariant")
        style_module.set_button(self.add_button, "plain")
        self.add_button.setIcon(icons.icon("plus", 14, "accent"))
        self.add_button.clicked.connect(lambda _checked=False: self.add_row())
        self.rejected = RejectedAlternativesEditor(
            self, leading_widget=self.add_button)
        self.rejected.changed.connect(self.changed.emit)
        column.addWidget(self.rejected)

    def _row_for(self, data: dict | None = None, *, suggested: bool = False) -> VariantRow:
        row = VariantRow(data, suggested=suggested, option_counts=self._option_counts,
                         forms=self._forms, parent=self)
        row.changed.connect(self._row_changed)
        row.removeRequested.connect(self._remove_row)
        return row

    def set_card(self, card: dict, decision: dict | None = None, *,
                 emit: bool = False) -> None:
        card = card if isinstance(card, dict) else {}
        decision = decision if isinstance(decision, dict) else {}
        self._forms = [str(form) for form in card.get("members") or []
                       if str(form or "").strip()]
        options = card.get("options") or []
        self._option_counts = {str(option.get("target") or ""): int(option.get("count") or 0)
                               for option in options if isinstance(option, dict)
                               and str(option.get("target") or "").strip()}
        variants = decision.get("contextual_variants")
        if not isinstance(variants, list) or not variants:
            variants = [{"target": option.get("target") or "", "context_cues": [],
                         "sense_label": "", "rationale": "", "evidence_segments": []}
                        for option in options if isinstance(option, dict)]
        self._clear_rows()
        for item in variants:
            self._add_row_widget(item if isinstance(item, dict) else {})
        self.rejected.set_items(decision.get("rejected_alternatives") or [])
        self._suggesting = False
        self._refresh_remove_states()
        if emit:
            self.changed.emit()

    def set_card_context(self, card: dict) -> None:
        """Remember the option counts/forms without replacing the current rows."""
        card = card if isinstance(card, dict) else {}
        self._forms = [str(form) for form in card.get("members") or []
                       if str(form or "").strip()]
        self._option_counts = {
            str(option.get("target") or ""): int(option.get("count") or 0)
            for option in card.get("options") or []
            if isinstance(option, dict) and str(option.get("target") or "").strip()}
        for row in self.rows:
            row._option_counts = dict(self._option_counts)
            row._forms = [form.casefold() for form in self._forms]
            row._refresh_count()

    def _clear_rows(self) -> None:
        for row in self.rows:
            row.hide()
            row.setParent(None)
            row.deleteLater()
        self.rows = []

    def _add_row_widget(self, data: dict, *, suggested: bool = False) -> VariantRow:
        row = self._row_for(data, suggested=suggested)
        self._rows_layout.addWidget(row)
        self.rows.append(row)
        return row

    def add_row(self, data: dict | None = None, *, suggested: bool = False) -> VariantRow:
        row = self._add_row_widget(data or {}, suggested=suggested)
        row.target.setFocus()
        self._refresh_remove_states()
        self.changed.emit()
        return row

    def set_suggestion(self, variants: list[dict], rejected: list[dict] | None = None,
                       *, emit: bool = True) -> None:
        self._clear_rows()
        for item in variants:
            if isinstance(item, dict):
                self._add_row_widget(item, suggested=True)
        self._suggesting = True
        self.rejected.set_items(rejected or [])
        self._refresh_remove_states()
        if emit:
            self.changed.emit()
        self.updateGeometry()

    def set_suggested(self, suggested: bool) -> None:
        self._suggesting = bool(suggested)
        for row in self.rows:
            row.set_suggested(self._suggesting)

    def _remove_row(self, row: VariantRow) -> None:
        if row in self.rows:
            self.rows.remove(row)
            row.hide()
            row.setParent(None)
            row.deleteLater()
            self._refresh_remove_states()
            self.changed.emit()

    def _row_changed(self) -> None:
        self.changed.emit()

    def _relayout_rows(self) -> None:
        self._rows_layout.invalidate()
        self.layout().invalidate()
        self.updateGeometry()
        self.layout().activate()

    def _refresh_remove_states(self) -> None:
        for row in self.rows:
            row._forms = [form.casefold() for form in self._forms]
        self.updateGeometry()

    def fields(self) -> list[dict]:
        return [row.data() for row in self.rows]

    def validation_problem(self) -> dict | None:
        variants = self.fields()
        targets = [item["target"] for item in variants if item["target"]]
        if len({target.casefold() for target in targets}) < 2:
            return {"code": "need_two_targets"}
        if len(variants) > 6:
            return {"code": "too_many_targets", "max": 6}
        forms = {form.casefold() for form in self._forms}
        seen: dict[str, str] = {}
        for item in variants:
            if not item["target"]:
                return {"code": "empty_target"}
            cues = item["context_cues"]
            if not cues:
                return {"code": "empty_cues", "target": item["target"]}
            if len(cues) > 8:
                return {"code": "too_many_cues", "target": item["target"]}
            for cue in cues:
                key = cue.casefold()
                if key in forms:
                    return {"code": "cue_equals_form", "cue": cue}
                if len(cue) > 80:
                    return {"code": "cue_too_long", "cue": cue}
                owner = seen.get(key)
                if owner is not None and owner != item["target"]:
                    return {"code": "duplicate_cue", "cue": cue,
                            "first": owner, "second": item["target"]}
                seen[key] = item["target"]
        return None


class UnifiedEditor(QWidget):
    """「统一译名」: one preferred target, an optional other target and a reason."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptUnifiedEditor")
        self._options: list[tuple[str, int]] = []
        self._buttons: list = []
        self._preferred = ""
        self._loading = False
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        row = QHBoxLayout()
        column.addLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.options_widget = QWidget(self)
        self.options_widget.setObjectName("transparent")
        self.options_flow = FlowRow(self.options_widget, spacing=8, fill=False)
        self.options_flow.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.options_widget, 1)
        self.other = QLineEdit(self)
        self.other.setObjectName("conceptOtherTarget")
        self.other.setPlaceholderText(i18n.tr("其他译名"))
        self.other.setAccessibleName(i18n.tr("其他译名"))
        self.other.setMaxLength(300)
        self.other.setFixedWidth(150)
        self.other.textEdited.connect(self._other_edited)
        row.addWidget(self.other)
        self.note = QLineEdit(self)
        self.note.setObjectName("conceptNote")
        self.note.setPlaceholderText(i18n.tr("理由（可选）"))
        self.note.setAccessibleName(i18n.tr("理由（可选）"))
        self.note.setMaxLength(240)
        self.note.textEdited.connect(self._edited)
        row.addWidget(self.note, 1)
        self.hint = QLabel("", self)
        self.hint.setObjectName("conceptHint")
        self.hint.setWordWrap(True)
        column.addWidget(self.hint)

    def _clear(self) -> None:
        self._buttons = []
        while self.options_flow.count():
            item = self.options_flow.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.options_flow.invalidate()

    def set_card(self, card: dict, decision: dict | None = None, *,
                 emit: bool = False) -> None:
        self._loading = True
        try:
            card = card if isinstance(card, dict) else {}
            decision = decision if isinstance(decision, dict) else {}
            self._options = [(str(option.get("target") or ""), int(option.get("count") or 0))
                             for option in card.get("options") or []
                             if isinstance(option, dict)
                             and str(option.get("target") or "").strip()]
            self._clear()
            for target, count in self._options:
                button = style_module.RadioButton(
                    i18n.tr("{v0}    {v1} 段", v0=target, v1=count), self.options_widget)
                button.setObjectName("conceptRadio")
                button.setAutoExclusive(False)
                button.clicked.connect(
                    lambda _checked=False, value=target: self._pick_option(value))
                self.options_flow.addWidget(button)
                self._buttons.append(button)
            preferred = str(decision.get("preferred_target") or "")
            if not preferred and self._options:
                preferred = self._options[0][0]
            self._apply_preferred(preferred)
            self.note.blockSignals(True)
            self.note.setText(str(decision.get("note") or ""))
            self.note.blockSignals(False)
            self._update_hint()
        finally:
            self._loading = False
        if emit:
            self.changed.emit()

    def _apply_preferred(self, preferred: str) -> None:
        self._preferred = str(preferred or "").strip()
        matched = False
        for button, (target, _count) in zip(self._buttons, self._options):
            checked = bool(self._preferred)
            checked = checked and target.casefold() == self._preferred.casefold()
            button.setChecked(checked)
            matched = matched or checked
        self.other.blockSignals(True)
        self.other.setText("" if matched or self._preferred in {
            target for target, _count in self._options} else self._preferred)
        self.other.blockSignals(False)

    def _pick_option(self, target: str) -> None:
        self._preferred = target
        for button, (option, _count) in zip(self._buttons, self._options):
            button.setChecked(option == target)
        self.other.blockSignals(True)
        self.other.clear()
        self.other.blockSignals(False)
        self._update_hint()
        self._edited()

    def _other_edited(self, text: str) -> None:
        self._preferred = text.strip()
        for button in self._buttons:
            button.setChecked(False)
        self._update_hint()
        self._edited()

    def _edited(self, *_args) -> None:
        if not self._loading:
            self.changed.emit()

    def _update_hint(self) -> None:
        selected = self._preferred.casefold()
        other = sum(count for target, count in self._options
                    if target.casefold() != selected)
        if other <= 0:
            self.hint.setVisible(False)
            return
        self.hint.setText(i18n.tr(
            "另外 {v0} 段用了别的译名。保存不会改译文，要改请到「查看全部用例」里勾选。",
            v0=other))
        self.hint.setVisible(True)

    def preferred_target(self) -> str:
        return self._preferred.strip()

    def note_text(self) -> str:
        return self.note.text().strip()

    def fields(self) -> dict:
        return {"preferred_target": self.preferred_target(),
                "note": self.note_text()}

    def set_suggestion(self, result: dict) -> None:
        self._loading = True
        try:
            preferred = str(result.get("preferred_target") or "").strip()
            if not preferred:
                for variant in result.get("variants") or []:
                    if isinstance(variant, dict) and str(variant.get("target") or "").strip():
                        preferred = str(variant["target"]).strip()
                        break
            self._apply_preferred(preferred)
            self.note.setText(str(result.get("reason") or "").strip())
            self._update_hint()
        finally:
            self._loading = False
        self.changed.emit()

    def set_data(self, preferred: str, note: str) -> None:
        self._loading = True
        try:
            self._apply_preferred(preferred)
            self.note.setText(str(note or ""))
            self._update_hint()
        finally:
            self._loading = False

    def validation_problem(self) -> dict | None:
        target = self.preferred_target()
        if not target:
            return {"code": "empty_preferred"}
        if len(target) > 300:
            return {"code": "preferred_too_long"}
        return None


__all__ = [
    "AutoTextEdit", "CueChip", "CueEditor", "RejectedRow",
    "RejectedAlternativesEditor", "VariantRow", "VariantTable",
    "UnifiedEditor", "looks_rtl",
]
