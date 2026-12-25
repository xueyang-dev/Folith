"""Project page tab: translation judgments (0.9.2 C5b).

The data comes from ``project_detail`` on the worker; this module only renders
it and edits/deletes through :mod:`folith.application.precedents`.  The list
is a real model/view so 1,000 rows stay cheap: no widgets are created per row.
"""
from __future__ import annotations

import copy
import math
import re
from datetime import datetime
from types import SimpleNamespace

from PySide6.QtCore import (QAbstractListModel, QModelIndex, QPointF, QRect, QRectF, QSize, Qt,
                            Signal)
from PySide6.QtGui import (QFont, QFontMetrics, QPainter, QPen, QTextLayout, QTextOption)
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListView,
                               QPushButton, QScrollArea, QSizePolicy, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)

from folith import project_precedents as _precedents_mod
from folith.application import precedents as _precedent_ops

from . import bootstrap, components, i18n, prompts
from . import style as style_module
from . import theme as theme_module
from .library_controls import TextPicker

PREVIEW_ROLE = Qt.ItemDataRole.UserRole + 1
ENTRY_ROLE = Qt.ItemDataRole.UserRole + 2
_CUE_SPLIT = re.compile(r"[,，、;；\n]+")
_LEFT_TOP = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
             | Qt.AlignmentFlag.AlignTop)


def _edit_signature_for_entry(entry: dict) -> tuple:
    rejected = tuple((str(item.get("target") or "").strip(),
                      str(item.get("reason") or "").strip())
                     for item in entry.get("rejected_alternatives") or [])
    note = str(entry.get("note") or "").strip()
    if _is_split(entry):
        variants = tuple((str(variant.get("target") or "").strip(),
                          tuple(str(cue) for cue in variant.get("context_cues") or []
                                if str(cue).strip()))
                         for variant in entry.get("contextual_variants") or [])
        return ("split", variants, note, rejected)
    return ("unified", str(entry.get("preferred_target") or "").strip(), note, rejected)


def _source_word(entry: dict) -> str:
    keys = [str(key) for key in entry.get("member_keys") or [] if str(key or "").strip()]
    if keys:
        return " / ".join(keys)
    return str(entry.get("source_title") or "")


def _is_split(entry: dict) -> bool:
    return bool(entry.get("keep_variants") or entry.get("contextual_variants"))


def _preview_text(entry: dict) -> str:
    if _is_split(entry):
        targets = [str(v.get("target") or "").strip()
                   for v in entry.get("contextual_variants") or []]
        targets = [target for target in targets if target]
        if targets:
            return " / ".join(targets)
        if str(entry.get("preferred_target") or "").strip():
            return str(entry.get("preferred_target")).strip()
    else:
        target = str(entry.get("preferred_target") or "").strip()
        if target:
            return target
    return str(entry.get("note") or "").strip()


def _identity(entry: dict) -> str:
    variants = "|".join(str(v.get("target") or "")
                        for v in entry.get("contextual_variants") or [])
    return "\x1f".join((
        str(entry.get("source_job_id") or ""),
        *[str(key) for key in entry.get("member_keys") or []],
        str(entry.get("preferred_target") or ""),
        variants,
        str(entry.get("source_title") or ""),
        str(entry.get("confirmed_at") or ""),
    ))


def _search_haystack(entry: dict) -> str:
    parts = [*[str(key) for key in entry.get("member_keys") or []],
             str(entry.get("preferred_target") or ""),
             str(entry.get("note") or ""),
             str(entry.get("scope_note") or ""),
             str(entry.get("source_title") or "")]
    for variant in entry.get("contextual_variants") or []:
        parts.extend((str(variant.get("target") or ""),
                      str(variant.get("sense_label") or ""),
                      str(variant.get("rationale") or "")))
    for rejected in entry.get("rejected_alternatives") or []:
        parts.extend((str(rejected.get("target") or ""),
                      str(rejected.get("reason") or "")))
    return "\n".join(part for part in parts if part).casefold()


def _format_when(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text.replace("T", " ")[:16]
    return i18n.tr('{v0} 月 {v1} 日', v0=moment.month, v1=moment.day)


def _book_display(title: str, job_id: str = "") -> str:
    text = str(title or "").strip()
    if not text:
        return str(job_id or "")
    if text.startswith("《") and text.endswith("》"):
        return text
    return i18n.tr('《{v0}》', v0=text)


def _parse_cues(text: str) -> list[str]:
    return [part.strip() for part in _CUE_SPLIT.split(str(text or "")) if part.strip()]


def _text_label(text: str, role: str, *, wrap: bool = True) -> QLabel:
    label = QLabel(str(text or ""))
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    style_module.set_text_role(label, role)
    return label


class _SourceValue(QWidget):
    SPACING = 6

    def __init__(self, label: QLabel, button: QPushButton | None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.label = label
        self.button = button
        label.setParent(self)
        label.setAlignment(_LEFT_TOP)
        label.setWordWrap(True)
        if button is not None:
            button.setParent(self)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt naming
        return True

    def _layout_for(self, width: float) -> tuple[int, int, int, int, int, int, int]:
        button = self.button
        button_w = button.sizeHint().width() if button is not None else 0
        button_h = button.sizeHint().height() if button is not None else 0
        gap = self.SPACING if button is not None else 0
        available = max(40, int(width) - button_w - gap)
        text = self.label.text()
        layout = QTextLayout(text, self.label.font())
        option = QTextOption()
        option.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute)
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        lines = []
        y = 0.0
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(available)
            line.setPosition(QPointF(0.0, y))
            lines.append((line.naturalTextWidth(), line.height(), y))
            y += line.height()
        layout.endLayout()
        if not lines:
            return 0, 0, 0, 0, 0, 0, 0
        total_h = y
        first_w = lines[0][0]
        if len(lines) == 1:
            label_w = min(available, max(1, int(math.ceil(first_w)) + 1))
        else:
            label_w = available
        last_w, last_h, last_y = lines[-1]
        label_h = int(math.ceil(total_h))
        if button is not None:
            button_y = last_y + (last_h - button_h) / 2.0
            offset = max(0, int(math.ceil(-button_y)))
            label_h += offset
            button_y += offset
            button_x = min(int(width) - button_w,
                           max(0, int(math.ceil(last_w)) + gap))
            height = max(label_h, int(math.ceil(button_y + button_h)))
        else:
            offset = 0
            button_x = button_y = 0
            height = label_h
        return label_w, label_h, offset, height, button_x, int(round(button_y)), button_w

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt naming
        if self.button is not None:
            button_h = self.button.sizeHint().height()
        else:
            button_h = 0
        _w, _h, _off, height, _x, _y, _bw = self._layout_for(width)
        return max(height, button_h) if self.button is not None else height

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(80, 20)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(180, self.heightForWidth(180))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        width = self.width()
        label_w, label_h, offset, height, button_x, button_y, button_w =             self._layout_for(width)
        self.label.setGeometry(0, offset, label_w, label_h)
        if self.button is not None:
            self.button.move(button_x, button_y)
            self.button.resize(button_w, self.button.sizeHint().height())
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)


class _PrecedentModel(QAbstractListModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rows: list[dict] = []

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        entry = self._rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return _source_word(entry)
        if role == PREVIEW_ROLE:
            return _preview_text(entry)
        if role == ENTRY_ROLE:
            return entry
        if role == Qt.ItemDataRole.ToolTipRole:
            preview = _preview_text(entry)
            return f"{_source_word(entry)}\n{preview}" if preview else _source_word(entry)
        return None

    def set_entries(self, entries: list[dict]) -> None:
        self.beginResetModel()
        self._rows = list(entries)
        self.endResetModel()

    def entry(self, row: int) -> dict:
        return self._rows[row]


class _PrecedentList(QListView):
    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        delegate = self.itemDelegate()
        if hasattr(delegate, "clear_hover"):
            delegate.clear_hover()
        super().leaveEvent(event)


class _PrecedentDelegate(QStyledItemDelegate):
    ROW_HEIGHT = 32
    WORD_WIDTH = 104

    def __init__(self, view: QListView, parent=None) -> None:
        super().__init__(parent or view)
        self._view = view
        self._hover = -1
        view.setMouseTracking(True)
        view.viewport().setMouseTracking(True)
        view.entered.connect(self._entered)

    def _entered(self, index: QModelIndex) -> None:
        self._set_hover(index.row())

    def clear_hover(self) -> None:
        self._set_hover(-1)

    def _set_hover(self, row: int) -> None:
        if row == self._hover:
            return
        self._hover = row
        self._view.viewport().update()

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(220, self.ROW_HEIGHT)

    def paint(self, painter, option, index) -> None:  # noqa: N802
        tokens = theme_module.tokens(style_module.current_theme())
        rect = QRect(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = index.row() == self._hover and not selected
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if selected or hovered:
            fill = tokens["bg-selected" if selected else "bg-hover"]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme_module.qcolor(fill))
            painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 1.5, -0.5, -1.5), 7, 7)
        if option.state & QStyle.StateFlag.State_HasFocus:
            pen = QPen(theme_module.qcolor(tokens["accent"]))
            pen.setWidthF(1.25)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(rect).adjusted(1.0, 2.0, -1.0, -2.0), 6, 6)

        source = _source_word(index.data(ENTRY_ROLE) or {})
        preview = str(index.data(PREVIEW_ROLE) or "")
        source_font = QFont(option.font)
        source_font.setWeight(QFont.Weight.Medium)
        left = rect.x() + 10
        source_rect = QRect(left, rect.y(), self.WORD_WIDTH, rect.height())
        preview_x = left + self.WORD_WIDTH + 8
        preview_rect = QRect(preview_x, rect.y(), max(0, rect.x() + rect.width() - 10 - preview_x),
                             rect.height())
        painter.setFont(source_font)
        painter.setPen(theme_module.qcolor(tokens["text-primary"]))
        metrics = QFontMetrics(source_font)
        painter.drawText(source_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         metrics.elidedText(source, Qt.TextElideMode.ElideRight, source_rect.width()))
        painter.setFont(option.font)
        painter.setPen(theme_module.qcolor(tokens["text-secondary"]))
        metrics = QFontMetrics(option.font)
        painter.drawText(preview_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         metrics.elidedText(preview, Qt.TextElideMode.ElideRight,
                                            preview_rect.width()))
        painter.restore()


class _BookFilterPicker(TextPicker):
    MAX_WIDTH = 220

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMaximumWidth(self.MAX_WIDTH)
        self.currentIndexChanged.connect(self.sync_tooltip)
        self.sync_tooltip()

    def sync_tooltip(self, *_args) -> None:
        data = self.currentData()
        self.setToolTip(str(data) if data else self.currentText())
        self.updateGeometry()


class _VariantRow(SimpleNamespace):
    pass


class PrecedentsPanel(QWidget):
    """Project-level translation judgments: list + detail + edit/delete."""

    openJobRequested = Signal(str)
    reloadRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project_id = ""
        self._entries: list[dict] = []
        self._index: list[str] = []
        self._job_exists: dict[str, bool] = {}
        self._filtered: list[dict] = []
        self._selected_identity = ""
        self._editing = False
        self._edit_expected: dict | None = None
        self._edit_split = False
        self._syncing = False
        self._detail_stale = False
        self._reset_detail_refs()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self.bar = QWidget()
        bar = QHBoxLayout(self.bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(10)
        self.search = components.SearchBar(
            i18n.tr('搜索原词、译名、理由或书名'), action="find", shortcut_scope=self)
        self.search.setAccessibleName(i18n.tr('搜索原词、译名、理由或书名'))
        self.search.textChanged.connect(self._filters_changed)
        bar.addWidget(self.search, 1)
        self.kind_filter = style_module.ComboBox()
        self.kind_filter.setObjectName("libraryPicker")
        self.kind_filter.setAccessibleName(i18n.tr('筛选判断类型'))
        for value, label in (("all", '分译和统一'), ("split", '只看分译'),
                             ("unified", '只看统一')):
            self.kind_filter.addItem(i18n.tr(label), value)
        self.kind_filter.currentIndexChanged.connect(self._filters_changed)
        bar.addWidget(self.kind_filter)
        self.book_filter = _BookFilterPicker()
        self.book_filter.setAccessibleName(i18n.tr('筛选来源书'))
        self.book_filter.currentIndexChanged.connect(self._filters_changed)
        bar.addWidget(self.book_filter)
        root.addWidget(self.bar)

        self.notice = style_module.NoticeStrip("", tone="danger")
        self.notice.setVisible(False)
        root.addWidget(self.notice)

        self.content = QWidget()
        content = QVBoxLayout(self.content)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        root.addWidget(self.content, 1)

        self.split = QWidget()
        split = QHBoxLayout(self.split)
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(0)
        content.addWidget(self.split, 1)

        left = QWidget()
        left.setFixedWidth(300)
        left_box = QVBoxLayout(left)
        left_box.setContentsMargins(8, 6, 8, 4)
        left_box.setSpacing(0)
        self.list_view = _PrecedentList()
        self.list_view.setModel(_PrecedentModel(self))
        self.model = self.list_view.model()
        self._delegate = _PrecedentDelegate(self.list_view, self)
        self.list_view.setItemDelegate(self._delegate)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setSelectionMode(_PrecedentList.SelectionMode.SingleSelection)
        self.list_view.setEditTriggers(_PrecedentList.EditTrigger.NoEditTriggers)
        self.list_view.setVerticalScrollMode(_PrecedentList.ScrollMode.ScrollPerPixel)
        self.list_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_view.setFrameShape(QFrame.Shape.NoFrame)
        self.list_view.setStyleSheet(
            "QListView { background: transparent; border: none; outline: none; }")
        self.list_view.viewport().setAutoFillBackground(False)
        self.list_view.setAccessibleName(i18n.tr('翻译判断列表'))
        self.list_view.selectionModel().currentChanged.connect(self._current_changed)
        left_box.addWidget(self.list_view, 1)
        split.addWidget(left, 0)

        divider = QFrame()
        divider.setObjectName("projectDivider")
        divider.setFixedWidth(1)
        split.addWidget(divider)

        right = QWidget()
        right.setMinimumWidth(0)
        right_box = QVBoxLayout(right)
        right_box.setContentsMargins(20, 14, 24, 8)
        right_box.setSpacing(0)
        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.detail_scroll.viewport().setAutoFillBackground(False)
        pane = QWidget()
        pane.setObjectName("transparent")
        QVBoxLayout(pane).setContentsMargins(0, 0, 0, 0)
        self.detail_scroll.setWidget(pane)
        self.detail_pane = pane
        right_box.addWidget(self.detail_scroll, 1)
        split.addWidget(right, 1)

        self.footer = QFrame()
        self.footer.setObjectName("listFooter")
        self.footer.setFixedHeight(34)
        footer = QHBoxLayout(self.footer)
        footer.setContentsMargins(20, 0, 24, 0)
        footer.setSpacing(8)
        self.footer_left = QLabel("")
        style_module.set_text_role(self.footer_left, "time")
        footer.addWidget(self.footer_left, 1)
        self.clear_filters_button = QPushButton(i18n.tr('清除筛选'))
        style_module.set_button(self.clear_filters_button, "plain", small=True)
        self.clear_filters_button.setAccessibleName(i18n.tr('清除筛选'))
        self.clear_filters_button.clicked.connect(self._clear_filters)
        footer.addWidget(self.clear_filters_button)
        self.footer_right = QLabel("")
        style_module.set_text_role(self.footer_right, "time")
        footer.addWidget(self.footer_right)
        content.addWidget(self.footer)

        self.no_result_state = style_module.EmptyState(
            icon="tag", page=True, title="", hint="")
        self.no_result_state.action_button.clicked.connect(self._clear_no_results)
        root.addWidget(self.no_result_state, 1)
        self.empty_state = style_module.EmptyState(
            icon="tag", page=True, title=i18n.tr('还没有翻译判断'),
            hint=i18n.tr('在任务里定下分译或统一译名，再把任务存入项目，就会出现在这里。'))
        root.addWidget(self.empty_state, 1)
        self.empty_state.setVisible(False)
        self.no_result_state.setVisible(False)
        self._refresh()

    # ------------------------------------------------------------- data loading
    def load(self, detail: dict) -> None:
        detail = detail or {}
        project = detail.get("project") or {}
        project_id = str(project.get("project_id") or detail.get("project_id") or "")
        entries = [dict(item) for item in (detail.get("precedents") or [])
                   if isinstance(item, dict)]
        job_exists = detail.get("precedent_job_exists")
        if not isinstance(job_exists, dict):
            job_exists = {str(task.get("job_id")): True
                          for task in detail.get("tasks") or []
                          if isinstance(task, dict) and task.get("job_id")}
        job_exists = {str(key): bool(value) for key, value in job_exists.items()}
        same_project = project_id == self._project_id
        if not same_project:
            self._project_id = project_id
            self._block_filters(True)
            self.search.clear()
            self.kind_filter.setCurrentIndex(0)
            self.book_filter.clear()
            self.book_filter.addItem(i18n.tr('全部来源书'), "")
            self._block_filters(False)
            self._editing = False
            self._edit_expected = None
            self._selected_identity = ""
            self.notice.set_text("")
        self._entries = entries
        self._job_exists = job_exists
        self._sort_and_index()
        if self._editing:
            self._detail_stale = True
            return
        self._rebuild_book_filter()
        self._refresh()

    def _block_filters(self, blocked: bool) -> None:
        for widget in (self.search, self.kind_filter, self.book_filter):
            widget.blockSignals(blocked)

    def _sort_and_index(self) -> None:
        self._entries.sort(key=lambda entry: (
            _source_word(entry).casefold(),
            str(entry.get("source_title") or "").casefold(),
            _preview_text(entry).casefold(),
            _identity(entry),
        ))
        self._index = [_search_haystack(entry) for entry in self._entries]

    def _rebuild_book_filter(self) -> None:
        current = self.book_filter.currentData()
        titles = sorted({str(entry.get("source_title") or "").strip()
                         for entry in self._entries if str(entry.get("source_title") or "").strip()},
                        key=str.casefold)
        self._block_filters(True)
        self.book_filter.clear()
        self.book_filter.addItem(i18n.tr('全部来源书'), "")
        for title in titles:
            self.book_filter.addItem(i18n.tr('《{v0}》', v0=title), title)
        index = self.book_filter.findData(current) if current else 0
        if index < 0:
            index = 0
        self.book_filter.setCurrentIndex(index)
        self.book_filter.sync_tooltip()
        self._block_filters(False)

    # -------------------------------------------------------------- list refresh
    def _filters_changed(self, *_args) -> None:
        self._refresh()

    def _refresh(self) -> None:
        needle = self.search.text().strip().casefold()
        kind = self.kind_filter.currentData() or "all"
        book = self.book_filter.currentData() or ""
        rows = []
        for entry, haystack in zip(self._entries, self._index):
            if kind == "split" and not _is_split(entry):
                continue
            if kind == "unified" and _is_split(entry):
                continue
            if book and str(entry.get("source_title") or "") != book:
                continue
            if needle and needle not in haystack:
                continue
            rows.append(entry)
        self._filtered = rows
        total = len(self._entries)
        self._syncing = True
        try:
            self.model.set_entries(rows)
        finally:
            self._syncing = False
        if not total:
            self.bar.setVisible(False)
            self.content.setVisible(False)
            self.no_result_state.setVisible(False)
            self.empty_state.setVisible(True)
            self._blank_detail()
            return
        self.empty_state.setVisible(False)
        self.bar.setVisible(True)
        if not rows:
            if self._editing:
                self.no_result_state.setVisible(False)
                self.content.setVisible(True)
                self.split.setVisible(True)
                self._clear_list_selection()
                self._update_footer()
                return
            self.content.setVisible(False)
            self.no_result_state.setVisible(True)
            self._blank_detail()
            query = self.search.text().strip()
            if query:
                self.no_result_state.set_text(
                    i18n.tr('没有找到「{v0}」', v0=query),
                    i18n.tr('已搜过全部 {v0} 条。', v0=f"{total:,}"))
                self.no_result_state.set_action(i18n.tr('清除搜索'), "plain")
            else:
                self.no_result_state.set_text(
                    i18n.tr('没有符合条件的判断'), i18n.tr('换个筛选条件试试。'))
                self.no_result_state.set_action(i18n.tr('清除筛选'), "plain")
            return
        self.no_result_state.setVisible(False)
        self.content.setVisible(True)
        self.split.setVisible(True)
        if self._editing:
            row = self._row_for_identity(self._selected_identity)
            if row >= 0:
                self._select_row(row, emit=False)
            else:
                self._clear_list_selection()
            self._update_footer()
            return
        row = self._row_for_identity(self._selected_identity)
        if row < 0:
            row = 0
        self._select_row(row, emit=False)
        self._selected_identity = _identity(rows[row])
        self._render_detail(rows[row])
        self._update_footer()

    def _row_for_identity(self, identity: str) -> int:
        if not identity:
            return -1
        for row, entry in enumerate(self._filtered):
            if _identity(entry) == identity:
                return row
        return -1

    def _select_row(self, row: int, *, emit: bool) -> None:
        if not (0 <= row < len(self._filtered)):
            return
        index = self.model.index(row, 0)
        self._syncing = True
        try:
            self.list_view.setCurrentIndex(index)
            selection = self.list_view.selectionModel()
            if selection is not None:
                from PySide6.QtCore import QItemSelectionModel

                selection.setCurrentIndex(
                    index, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            self.list_view.scrollTo(index, _PrecedentList.ScrollHint.EnsureVisible)
        finally:
            self._syncing = False
        if emit:
            self._selected_identity = _identity(self._filtered[row])

    def _clear_list_selection(self) -> None:
        self._syncing = True
        try:
            self.list_view.clearSelection()
            self.list_view.setCurrentIndex(QModelIndex())
        finally:
            self._syncing = False

    def _restore_edit_selection(self) -> None:
        row = self._row_for_identity(self._selected_identity)
        if row >= 0:
            self._select_row(row, emit=False)
        else:
            self._clear_list_selection()

    def _edit_signature(self) -> tuple:
        rejected = tuple((row.target_edit.text().strip(), row.reason_edit.text().strip())
                         for row in self.rejected_rows)
        note = self.note_edit.text().strip() if self.note_edit is not None else ""
        if self._edit_split:
            variants = tuple((row.target_edit.text().strip(),
                              tuple(_parse_cues(row.cues_edit.text())))
                             for row in self.variant_rows)
            return ("split", variants, note, rejected)
        target = self.target_edit.text().strip() if self.target_edit is not None else ""
        return ("unified", target, note, rejected)

    def _has_edit_changes(self) -> bool:
        if not self._editing or self._edit_expected is None:
            return False
        return self._edit_signature() != _edit_signature_for_entry(self._edit_expected)

    def has_unsaved_changes(self) -> bool:
        """翻译判断页是否有尚未保存的编辑。"""
        return self._has_edit_changes()

    def discard_unsaved_changes(self) -> None:
        """放弃当前未保存的编辑，回到保存前的详情。"""
        if self._editing:
            self._cancel_edit()

    def _confirm_discard_edit(self) -> bool:
        if bootstrap.automation():
            return True
        return prompts.ConfirmDialog.ask(
            self, i18n.tr('编辑尚未保存'),
            i18n.tr('切换判断会丢弃还没保存的修改。确定放弃吗？'),
            yes=i18n.tr('放弃修改'), no=i18n.tr('继续编辑'), tone="danger")

    def _current_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        if self._syncing or not current.isValid():
            return
        row = current.row()
        if not (0 <= row < len(self._filtered)):
            return
        entry = self._filtered[row]
        if self._editing:
            if _identity(entry) == self._selected_identity:
                self._update_footer()
                return
            if self._has_edit_changes() and not self._confirm_discard_edit():
                self._restore_edit_selection()
                self._update_footer()
                return
            self._editing = False
            self._edit_expected = None
            self._edit_split = False
            self.notice.set_text("")
        self._selected_identity = _identity(entry)
        self._render_detail(entry)
        self._update_footer()

    def _update_footer(self) -> None:
        total = len(self._entries)
        shown = len(self._filtered)
        if not total or not shown:
            self.footer.setVisible(False)
            return
        filtered = bool(self.search.text().strip()
                        or (self.kind_filter.currentData() or "all") != "all"
                        or (self.book_filter.currentData() or ""))
        if filtered:
            self.footer_left.setText(i18n.tr('{v0} 条里找到 {v1} 条',
                                             v0=f"{total:,}", v1=f"{shown:,}"))
            self.clear_filters_button.setVisible(True)
        else:
            self.footer_left.setText(i18n.tr('{v0} 条，按原词排序', v0=f"{total:,}"))
            self.clear_filters_button.setVisible(False)
        row = self.list_view.currentIndex().row()
        self.footer_right.setText(
            i18n.tr('第 {v0} 条', v0=row + 1) if 0 <= row < shown else "")
        self.footer.setVisible(True)

    def _clear_filters(self) -> None:
        self._block_filters(True)
        self.search.clear()
        self.kind_filter.setCurrentIndex(0)
        self.book_filter.setCurrentIndex(0 if self.book_filter.count() else -1)
        self._block_filters(False)
        if not self._editing:
            self.notice.set_text("")
        self._refresh()

    def _clear_no_results(self) -> None:
        if self.search.text().strip():
            self.search.clear()
        else:
            self._clear_filters()

    # -------------------------------------------------------------- detail view
    def _selected_entry(self) -> dict | None:
        row = self.list_view.currentIndex().row()
        if 0 <= row < len(self._filtered):
            return self._filtered[row]
        return None

    def _reset_detail_refs(self) -> None:
        self.edit_button = None
        self.delete_button = None
        self.open_job_button = None
        self.save_button = None
        self.cancel_button = None
        self.target_edit = None
        self.note_edit = None
        self.add_variant_button = None
        self.add_rejected_button = None
        self.variant_rows: list[_VariantRow] = []
        self.rejected_rows: list[_VariantRow] = []

    def _set_detail_pane(self, pane: QWidget) -> None:
        old = self.detail_scroll.takeWidget()
        self.detail_scroll.setWidget(pane)
        self.detail_pane = pane
        if old is not None:
            old.hide()
            old.deleteLater()

    def _blank_detail(self) -> None:
        self._reset_detail_refs()
        pane = QWidget()
        pane.setObjectName("transparent")
        QVBoxLayout(pane)
        self._set_detail_pane(pane)

    def _new_detail_pane(self) -> tuple[QWidget, QVBoxLayout]:
        self._reset_detail_refs()
        pane = QWidget()
        pane.setObjectName("transparent")
        pane.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        return pane, layout

    def _detail_header(self, layout: QVBoxLayout, entry: dict, *, editing: bool) -> None:
        row = QHBoxLayout()
        layout.addLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        title = QLabel(_source_word(entry))
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        style_module.set_text_role(title, "card-title")
        title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
                           | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        meta = QLabel(i18n.tr('正在编辑') if editing
                      else i18n.tr('分译') if _is_split(entry) else i18n.tr('统一'))
        style_module.set_text_role(meta, "meta")
        row.addWidget(meta, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        if editing:
            return
        self.edit_button = QPushButton(i18n.tr('编辑'))
        style_module.set_button(self.edit_button, "quiet", small=True)
        style_module.set_button_icon(self.edit_button, "edit", 14)
        self.edit_button.setAccessibleName(i18n.tr('编辑'))
        self.edit_button.clicked.connect(self._start_edit)
        row.addWidget(self.edit_button, 0, Qt.AlignmentFlag.AlignTop)
        self.delete_button = style_module.icon_button("trash", i18n.tr('删除'))
        self.delete_button.setAccessibleName(i18n.tr('删除'))
        self.delete_button.clicked.connect(self._delete_selected)
        row.addWidget(self.delete_button, 0, Qt.AlignmentFlag.AlignTop)

    def _render_detail(self, entry: dict) -> None:
        pane, layout = self._new_detail_pane()
        self._detail_header(layout, entry, editing=False)
        grid = QGridLayout()
        layout.addLayout(grid)
        grid.setContentsMargins(0, 10, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(5)
        grid.setColumnStretch(1, 1)
        row = 0
        if _is_split(entry):
            for variant in entry.get("contextual_variants") or []:
                target = str(variant.get("target") or "")
                cues = [str(cue) for cue in variant.get("contextual_cues")
                        or variant.get("context_cues") or [] if str(cue).strip()]
                sense = str(variant.get("sense_label") or "").strip()
                rationale = str(variant.get("rationale") or "").strip()
                left = QLabel(target)
                left.setTextFormat(Qt.TextFormat.PlainText)
                left.setWordWrap(True)
                left.setMaximumWidth(170)
                style_module.set_text_role(left, "name")
                left.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
                                  | Qt.AlignmentFlag.AlignTop)
                grid.addWidget(left, row, 0, Qt.AlignmentFlag.AlignTop)
                lines = []
                if cues:
                    lines.append(i18n.tr('见到 {v0}', v0=i18n.list_separator().join(cues)))
                if sense and rationale:
                    lines.append(i18n.tr('{v0}，{v1}', v0=sense, v1=rationale))
                elif sense or rationale:
                    lines.append(sense or rationale)
                if lines:
                    value = _text_label("\n".join(lines), "meta")
                    value.setAlignment(_LEFT_TOP)
                    grid.addWidget(value, row, 1, Qt.AlignmentFlag.AlignTop)
                row += 1
        else:
            target = str(entry.get("preferred_target") or "")
            if target:
                label = QLabel(i18n.tr('译名'))
                style_module.set_text_role(label, "meta")
                label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
                                   | Qt.AlignmentFlag.AlignTop)
                grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
                value = _text_label(target, "body")
                value.setAlignment(_LEFT_TOP)
                grid.addWidget(value, row, 1, Qt.AlignmentFlag.AlignTop)
                row += 1
        rejected = [item for item in entry.get("rejected_alternatives") or []
                    if str(item.get("target") or "").strip()]
        if rejected:
            label = QLabel(i18n.tr('不用'))
            style_module.set_text_role(label, "meta")
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
                               | Qt.AlignmentFlag.AlignTop)
            grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
            holder = QWidget()
            holder_layout = QVBoxLayout(holder)
            holder_layout.setContentsMargins(0, 0, 0, 0)
            holder_layout.setSpacing(2)
            for item in rejected:
                target = str(item.get("target") or "").strip()
                reason = str(item.get("reason") or "").strip()
                text = (f"{target}{i18n.pair_separator()}{reason}" if reason else target)
                value = _text_label(text, "meta")
                value.setAlignment(_LEFT_TOP)
                holder_layout.addWidget(value)
            grid.addWidget(holder, row, 1, Qt.AlignmentFlag.AlignTop)
            row += 1
        note = str(entry.get("note") or "").strip()
        if note:
            label = QLabel(i18n.tr('理由'))
            style_module.set_text_role(label, "meta")
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
                               | Qt.AlignmentFlag.AlignTop)
            grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
            value = _text_label(note, "body")
            value.setAlignment(_LEFT_TOP)
            grid.addWidget(value, row, 1, Qt.AlignmentFlag.AlignTop)
            row += 1

        source_job_id = str(entry.get("source_job_id") or "")
        source_title = str(entry.get("source_title") or "")
        when = _format_when(entry.get("confirmed_at") or entry.get("project_edited_at"))
        label = QLabel(i18n.tr('来源'))
        style_module.set_text_role(label, "meta")
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
                           | Qt.AlignmentFlag.AlignTop)
        grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
        book_text = _book_display(source_title, source_job_id)
        if when:
            when = when.replace(" ", "\u00a0")
            book_text = f"{book_text} · {when}" if book_text else when
        source_label = _text_label(book_text, "meta")
        source_label.setAlignment(_LEFT_TOP)
        source_label.setToolTip(source_title or source_job_id)
        if source_job_id and self._job_exists.get(source_job_id, False):
            self.open_job_button = QPushButton(i18n.tr('打开任务'))
            style_module.set_button(self.open_job_button, "plain", small=True)
            self.open_job_button.setAccessibleName(i18n.tr('打开任务'))
            self.open_job_button.clicked.connect(
                lambda _checked=False, job=source_job_id: self.openJobRequested.emit(job))
        source_holder = _SourceValue(source_label, self.open_job_button)
        grid.addWidget(source_holder, row, 1, Qt.AlignmentFlag.AlignTop)
        row += 1
        layout.addStretch(1)
        self._set_detail_pane(pane)

    # -------------------------------------------------------------------- edit
    def _start_edit(self) -> None:
        entry = self._selected_entry()
        if entry is None or self._editing:
            return
        self._edit_expected = copy.deepcopy(entry)
        self._edit_split = _is_split(entry)
        self._editing = True
        self._detail_stale = False
        self.notice.set_text("")
        self._render_edit(entry)

    def _cancel_edit(self) -> None:
        self._editing = False
        self._edit_expected = None
        self._edit_split = False
        self.notice.set_text("")
        self._rebuild_book_filter()
        self._refresh()

    def _render_edit(self, entry: dict) -> None:
        pane, layout = self._new_detail_pane()
        self._detail_header(layout, entry, editing=True)
        form = QVBoxLayout()
        layout.addLayout(form)
        form.setContentsMargins(0, 10, 0, 0)
        form.setSpacing(8)

        if self._edit_split:
            variants_key = "contextual_variants"
            variants_holder = QWidget()
            variants_layout = QVBoxLayout(variants_holder)
            variants_layout.setContentsMargins(0, 0, 0, 0)
            variants_layout.setSpacing(8)
            self._variant_layout = variants_layout
            form.addWidget(variants_holder)
            variants = list(entry.get(variants_key) or [])
            if not variants:
                variants = []
            for variant in variants:
                self._append_variant_row(variant)
            self.add_variant_button = QPushButton(i18n.tr('添加译名'))
            style_module.set_button(self.add_variant_button, "quiet", small=True)
            style_module.set_button_icon(self.add_variant_button, "plus", 14)
            self.add_variant_button.setAccessibleName(i18n.tr('添加译名'))
            self.add_variant_button.clicked.connect(lambda: self._append_variant_row(None))
            form.addWidget(self.add_variant_button, 0, Qt.AlignmentFlag.AlignLeft)
        else:
            row = QHBoxLayout()
            form.addLayout(row)
            row.setSpacing(8)
            label = QLabel(i18n.tr('译名'))
            style_module.set_text_role(label, "meta")
            label.setFixedWidth(86)
            row.addWidget(label)
            self.target_edit = QLineEdit(str(entry.get("preferred_target") or ""))
            self.target_edit.setPlaceholderText(i18n.tr('译名'))
            self.target_edit.setAccessibleName(i18n.tr('译名'))
            font = self.target_edit.font()
            font.setWeight(QFont.Weight.DemiBold)
            self.target_edit.setFont(font)
            row.addWidget(self.target_edit, 1)

        rejected_holder = QWidget()
        rejected_layout = QVBoxLayout(rejected_holder)
        rejected_layout.setContentsMargins(0, 0, 0, 0)
        rejected_layout.setSpacing(6)
        self._rejected_layout = rejected_layout
        form.addWidget(rejected_holder)
        for item in entry.get("rejected_alternatives") or []:
            self._append_rejected_row(item)
        self._relabel_rejected_rows()
        self.add_rejected_button = QPushButton(i18n.tr('添加不用的译名'))
        style_module.set_button(self.add_rejected_button, "quiet", small=True)
        style_module.set_button_icon(self.add_rejected_button, "plus", 14)
        self.add_rejected_button.setAccessibleName(i18n.tr('添加不用的译名'))
        self.add_rejected_button.clicked.connect(lambda: self._append_rejected_row(None))
        form.addWidget(self.add_rejected_button, 0, Qt.AlignmentFlag.AlignLeft)

        note_row = QHBoxLayout()
        form.addLayout(note_row)
        note_row.setSpacing(8)
        note_label = QLabel(i18n.tr('理由'))
        style_module.set_text_role(note_label, "meta")
        note_label.setFixedWidth(86)
        note_row.addWidget(note_label)
        self.note_edit = QLineEdit(str(entry.get("note") or ""))
        self.note_edit.setPlaceholderText(i18n.tr('理由（可选）'))
        self.note_edit.setAccessibleName(i18n.tr('理由'))
        note_row.addWidget(self.note_edit, 1)

        hint = _text_label(i18n.tr('只影响以后沿用它的书。已经沿用的书不变。'), "time")
        form.addWidget(hint)

        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.setSpacing(8)
        actions.addStretch(1)
        self.cancel_button = QPushButton(i18n.tr('取消'))
        style_module.set_button(self.cancel_button, "quiet")
        self.cancel_button.setAccessibleName(i18n.tr('取消'))
        self.cancel_button.clicked.connect(self._cancel_edit)
        actions.addWidget(self.cancel_button)
        self.save_button = QPushButton(i18n.tr('保存'))
        style_module.set_button(self.save_button, "primary")
        self.save_button.setAccessibleName(i18n.tr('保存'))
        self.save_button.clicked.connect(self._save_edit)
        actions.addWidget(self.save_button)
        layout.addStretch(1)
        self._set_detail_pane(pane)
        if self.target_edit is not None:
            self.target_edit.setFocus()
        elif self.variant_rows:
            self.variant_rows[0].target_edit.setFocus()

    def _append_variant_row(self, original: dict | None) -> None:
        variant = dict(original or {})
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        target = QLineEdit(str(variant.get("target") or ""))
        target.setPlaceholderText(i18n.tr('译名'))
        target.setAccessibleName(i18n.tr('译名'))
        font = target.font()
        font.setWeight(QFont.Weight.DemiBold)
        target.setFont(font)
        cues = QLineEdit("、".join(str(cue) for cue in variant.get("context_cues") or []))
        cues.setPlaceholderText(i18n.tr('线索：用逗号分隔'))
        cues.setAccessibleName(i18n.tr('线索'))
        remove = style_module.icon_button("trash", i18n.tr('删除译名'))
        remove.setAccessibleName(i18n.tr('删除译名'))
        entry = _VariantRow(widget=holder, target_edit=target, cues_edit=cues,
                            remove_button=remove, original=original)
        entry.reason_edit = None
        self.variant_rows.append(entry)
        row.addWidget(target, 1)
        row.addWidget(cues, 1)
        row.addWidget(remove)
        remove.clicked.connect(lambda _checked=False, item=entry: self._remove_variant_row(item))
        if hasattr(self, "_variant_layout"):
            self._variant_layout.addWidget(holder)

    def _remove_variant_row(self, row: _VariantRow) -> None:
        if row not in self.variant_rows:
            return
        self.variant_rows.remove(row)
        row.widget.hide()
        row.widget.setParent(None)
        row.widget.deleteLater()

    def _append_rejected_row(self, original: dict | None) -> None:
        item = dict(original or {})
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        label = QLabel(i18n.tr('不用'))
        style_module.set_text_role(label, "meta")
        label.setFixedWidth(86)
        target = QLineEdit(str(item.get("target") or ""))
        target.setPlaceholderText(i18n.tr('不用的译名'))
        target.setAccessibleName(i18n.tr('不用的译名'))
        reason = QLineEdit(str(item.get("reason") or ""))
        reason.setPlaceholderText(i18n.tr('理由（可选）'))
        reason.setAccessibleName(i18n.tr('理由（可选）'))
        remove = style_module.icon_button("trash", i18n.tr('删除译名'))
        remove.setAccessibleName(i18n.tr('删除译名'))
        entry = _VariantRow(widget=holder, label=label, target_edit=target,
                            reason_edit=reason, remove_button=remove, original=original)
        entry.cues_edit = None
        self.rejected_rows.append(entry)
        row.addWidget(label)
        row.addWidget(target, 1)
        row.addWidget(reason, 1)
        row.addWidget(remove)
        remove.clicked.connect(lambda _checked=False, item=entry: self._remove_rejected_row(item))
        if hasattr(self, "_rejected_layout"):
            self._rejected_layout.addWidget(holder)

    def _remove_rejected_row(self, row: _VariantRow) -> None:
        if row not in self.rejected_rows:
            return
        self.rejected_rows.remove(row)
        row.widget.hide()
        row.widget.setParent(None)
        row.widget.deleteLater()
        self._relabel_rejected_rows()

    def _relabel_rejected_rows(self) -> None:
        for index, row in enumerate(self.rejected_rows):
            row.label.setText(i18n.tr('不用') if index == 0 else "")

    def _build_changes(self) -> tuple[dict | None, str | None]:
        changes: dict = {}
        if self._edit_split:
            variants = []
            for row in self.variant_rows:
                target = row.target_edit.text().strip()
                cues = _parse_cues(row.cues_edit.text())
                if not target and not cues:
                    if row.original is not None:
                        return None, i18n.tr('请填写译名')
                    continue
                if not target:
                    return None, i18n.tr('请填写译名')
                variant = dict(row.original or {})
                variant["target"] = target
                variant["context_cues"] = cues
                variants.append(variant)
            changes["contextual_variants"] = variants
            changes["note"] = self.note_edit.text().strip()
        else:
            target = self.target_edit.text().strip()
            if not target:
                return None, i18n.tr('请填写译名')
            changes["preferred_target"] = target
            changes["note"] = self.note_edit.text().strip()
        rejected = []
        for row in self.rejected_rows:
            target = row.target_edit.text().strip()
            reason = row.reason_edit.text().strip()
            if not target and not reason:
                continue
            if not target:
                return None, i18n.tr('请填写译名')
            rejected.append({"target": target, "reason": reason})
        changes["rejected_alternatives"] = rejected
        return changes, None

    def _save_edit(self) -> None:
        if not self._editing or self._edit_expected is None:
            return
        changes, error = self._build_changes()
        if error:
            self.notice.set_text(error)
            return
        expected = self._edit_expected
        try:
            saved = _precedent_ops.edit_precedent(self._project_id, expected, changes)
        except ValueError as exc:
            self.notice.set_text(i18n.tr_dynamic(str(exc)))
            return
        except OSError:
            self.notice.set_text(i18n.tr('保存失败，请稍后再试。'))
            return
        self.notice.set_text("")
        self._editing = False
        self._edit_expected = None
        self._edit_split = False
        entries = _precedents_mod.normalize_precedents(saved.get(_precedents_mod.KEY))
        self._entries = entries
        self._job_exists = {**self._job_exists}
        key = _precedent_ops.precedent_key(expected)
        edited = next((entry for entry in self._entries
                       if _precedent_ops.precedent_key(entry) == key
                       and str(entry.get("source_title") or "")
                       == str(expected.get("source_title") or "")
                       and str(entry.get("confirmed_at") or "")
                       == str(expected.get("confirmed_at") or "")), None)
        if edited is None:
            edited = next((entry for entry in self._entries
                           if _precedent_ops.precedent_key(entry) == key), None)
        self._selected_identity = _identity(edited) if edited is not None else ""
        self._sort_and_index()
        self._rebuild_book_filter()
        self._refresh()
        self.reloadRequested.emit()

    # ------------------------------------------------------------------ delete
    def _delete_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None or not self._project_id:
            return
        word = _source_word(entry)
        if not bootstrap.automation() and not prompts.ConfirmDialog.ask(
                self, i18n.tr('删除「{v0}」的判断？', v0=word),
                i18n.tr('以后的书不会再提示沿用它。已经沿用的书不变。'),
                yes=i18n.tr('删除'), no=i18n.tr('取消'), tone="danger"):
            return
        old_filtered = list(self._filtered)
        old_row = self.list_view.currentIndex().row()
        next_identity = ""
        for offset in range(1, len(old_filtered) + 1):
            ahead = old_row + offset
            if ahead < len(old_filtered):
                next_identity = _identity(old_filtered[ahead])
                break
            behind = old_row - offset
            if behind >= 0:
                next_identity = _identity(old_filtered[behind])
                break
        try:
            saved = _precedent_ops.delete_precedent(self._project_id, entry)
        except ValueError as exc:
            self.notice.set_text(i18n.tr_dynamic(str(exc)))
            return
        except OSError:
            self.notice.set_text(i18n.tr('删除失败，请稍后再试。'))
            return
        self.notice.set_text("")
        self._editing = False
        self._edit_expected = None
        self._edit_split = False
        self._entries = _precedents_mod.normalize_precedents(saved.get(_precedents_mod.KEY))
        self._selected_identity = next_identity
        self._sort_and_index()
        self._rebuild_book_filter()
        self._refresh()
        self.reloadRequested.emit()

    # ------------------------------------------------------------------ keyboard
    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.key() == Qt.Key.Key_Escape and self._editing:
            self._cancel_edit()
            event.accept()
            return
        super().keyPressEvent(event)
