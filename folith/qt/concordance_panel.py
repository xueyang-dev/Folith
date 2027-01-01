"""Workbench bilingual concordance panel (#149).

A CAT-standard "how was this phrase translated before?" search: keyword in the
source or the target direction across the project TM and the current task, with
provenance, review state and a jump back to the segment.

Design notes that matter for the rest of the app:

* the search runs on :class:`folith.qt.workers.TaskRunner`, never on the GUI
  thread, and a stale result is dropped by generation number;
* the worker gets its **own snapshot** of the state/TM, so switching tasks while
  a search is queued can neither crash nor write a wrong result into the list;
* only :data:`RENDER_LIMIT` results become widgets.  A concordance over a big
  book can match thousands of rows; building one card per row is exactly the
  "many widgets at once" problem the workbench table just moved away from.
* colors come from the theme tokens, so the highlight and the meta text work in
  the dark theme too (the first draft hard-coded amber-on-white).
"""
from __future__ import annotations

import html
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy,
    QToolButton, QVBoxLayout, QWidget,
)

from folith import concordance
from . import components
from . import i18n, icons
from . import style as style_module
from . import theme as theme_module
from .style import Card
from .workers import TaskRunner

#: Shown in the status line whenever there is nothing to report (idle, cleared
#: query, invalidated in-flight search).
IDLE_HINT = '输入关键词并检索项目语料库与任务'

#: How many hits are turned into widgets.  The engine still returns up to its
#: own ``limit`` (500); the panel says how many were found, not only rendered.
RENDER_LIMIT = 100


def _tokens() -> Dict[str, str]:
    return theme_module.tokens(style_module.current_theme())


def origin_label(item: concordance.ConcordanceItem) -> str:
    """Localized provenance for the badge row.

    The engine keeps a plain ``origin`` string for the CLI and the tests; the
    panel translates the two project-TM kinds so an English UI does not show a
    Chinese provenance.  A task hit is ``task name #segment`` — the name is user
    data and stays as stored.
    """
    if item.origin_type == "tm_import":
        return i18n.tr('项目 TM（TMX 导入）')
    if item.origin_type == "tm_reviewed":
        return i18n.tr('项目 TM（审校入库）')
    return item.origin


def _stamp(value: str) -> str:
    """Shorten an ISO timestamp for the badge row ("2026-11-20 10:00").

    The value stays whatever the writer stored; only seconds and the ``T``
    separator are dropped, because the full string does not fit a 400 px panel
    and the seconds never help a translator.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    return text.replace("T", " ")[:16]


def highlight_html(text: str, spans: Sequence[Tuple[int, int]], background: str,
                   ink: str = "inherit") -> str:
    """Escape ``text`` and wrap ``spans`` in a themed highlight.

    Overlapping spans are merged first so a query matching inside itself cannot
    produce nested tags.
    """
    if not text:
        return ""
    merged: List[Tuple[int, int]] = []
    for start, end in sorted(spans or (), key=lambda span: span[0]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    parts: List[str] = []
    last = 0
    for start, end in merged:
        if start > last:
            parts.append(html.escape(text[last:start]))
        parts.append(
            f"<span style='background-color: {background}; color: {ink}; "
            f"font-weight: 600; border-radius: 2px; padding: 0 2px;'>"
            f"{html.escape(text[start:end])}</span>")
        last = end
    if last < len(text):
        parts.append(html.escape(text[last:]))
    return "".join(parts)


def _row(spacing: int) -> Tuple[QWidget, QHBoxLayout]:
    """A horizontal row as a real widget.

    The layout-order guard (#326) rejects ``outer.addLayout(inner)`` after
    ``inner`` already holds widgets: PySide wraps them in a ``QWidgetItem`` that
    outlives the C++ item and a later allocation at the same address segfaults.
    Wrapping the row in its own widget and adding *that* is the safe form.
    """
    holder = QWidget()
    layout = QHBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    holder.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    return holder, layout


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            # takeAt() already detached the layout item; reparenting a PySide
            # wrapper that Qt is about to delete is the #326 crash shape, so the
            # widget is only hidden and scheduled for deletion.
            widget.hide()
            widget.deleteLater()


class ConcordancePanel(QWidget):
    """Bilingual corpus concordance search panel (left column of the workbench)."""

    closeRequested = Signal()
    insertRequested = Signal(str)          # target text for the active editor
    navigateRequested = Signal(str, int)  # (job_id, segment_index)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state: Optional[Dict[str, Any]] = None
        self._project_id: Optional[str] = None
        self._tm: Optional[Dict[str, Any]] = None
        self._extra_jobs: Optional[Sequence[Dict[str, Any]]] = None
        self._runner = TaskRunner(self, max_threads=2)
        self._items: List[concordance.ConcordanceItem] = []
        self._generation = 0
        self._total = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(theme_module.SPACE["sm"])

        header_holder, header = _row(theme_module.SPACE["sm"])
        self.title_label = QLabel(i18n.tr('语料检索'))
        self.title_label.setObjectName("sectionTitle")
        header.addWidget(self.title_label, 1)

        self.close_button = QToolButton()
        self.close_button.setObjectName("roundButton")
        self.close_button.setIcon(icons.icon("x", 16, "text-secondary"))
        self.close_button.setIconSize(QSize(16, 16))
        self.close_button.setToolTip(i18n.tr('收起语料检索'))
        self.close_button.setAccessibleName(i18n.tr('收起语料检索'))
        self.close_button.clicked.connect(self.closeRequested.emit)
        header.addWidget(self.close_button)
        root.addWidget(header_holder)

        self.query_edit = QLineEdit()
        self.query_edit.setObjectName("searchField")
        self.query_edit.setPlaceholderText(i18n.tr('输入关键词检索…'))
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.setAccessibleName(i18n.tr('检索关键词'))
        self.query_edit.addAction(icons.icon("search", 16, "text-muted"),
                                  QLineEdit.ActionPosition.LeadingPosition)
        self.query_edit.returnPressed.connect(self.search)
        self.query_edit.textChanged.connect(self._invalidate_search)
        root.addWidget(self.query_edit)

        controls_holder, controls = _row(theme_module.SPACE["xs"])

        self.direction_box = style_module.ComboBox()
        self.direction_box.addItem(i18n.tr('检索源文'), "source")
        self.direction_box.addItem(i18n.tr('检索译文'), "target")
        self.direction_box.setAccessibleName(i18n.tr('检索方向'))
        self.direction_box.currentIndexChanged.connect(self._on_filter_changed)
        controls.addWidget(self.direction_box, 1)

        self.sort_box = style_module.ComboBox()
        self.sort_box.addItem(i18n.tr('按相关度排序'), "relevance")
        self.sort_box.addItem(i18n.tr('按时间排序'), "time")
        self.sort_box.setAccessibleName(i18n.tr('结果排序'))
        self.sort_box.currentIndexChanged.connect(self._on_filter_changed)
        controls.addWidget(self.sort_box, 1)

        self.search_button = QPushButton(i18n.tr('检索'))
        self.search_button.setIcon(icons.icon("search", 16, "text-secondary"))
        style_module.set_button(self.search_button, "secondary")
        self.search_button.clicked.connect(self.search)
        controls.addWidget(self.search_button)
        root.addWidget(controls_holder)

        self.status_label = QLabel(i18n.tr(IDLE_HINT))
        self.status_label.setObjectName("hint")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)

        self.results_container = QWidget()
        self.results_layout = QVBoxLayout(self.results_container)
        self.results_layout.setContentsMargins(0, 0, 0, 0)
        self.results_layout.setSpacing(theme_module.SPACE["sm"])
        self.results_layout.addStretch(1)
        self.scroll.setWidget(self.results_container)
        self.results_container.setAutoFillBackground(False)   # setWidget 会把它打开
        root.addWidget(self.scroll, 1)

    # -- context ----------------------------------------------------------
    def set_context(self, state: Optional[Dict[str, Any]] = None,
                    project_id: Optional[str] = None,
                    tm: Optional[Dict[str, Any]] = None,
                    extra_jobs: Optional[Sequence[Dict[str, Any]]] = None) -> None:
        """Hand the panel the snapshot a search should read.

        A different task (or a new state revision) invalidates what is on screen:
        results that point at segments of the previous task would navigate into
        the wrong place.
        """
        previous = ((self._state or {}).get("job_id"),
                    (self._state or {}).get("snapshot_revision"),
                    self._project_id)
        incoming = ((state or {}).get("job_id"),
                    (state or {}).get("snapshot_revision"),
                    project_id if project_id is not None else self._project_id)
        self._state = state
        if project_id is not None:
            self._project_id = project_id
        self._tm = tm
        self._extra_jobs = extra_jobs
        if previous != incoming:
            self._invalidate_search()

    def set_query(self, query: str, direction: str = "source") -> None:
        """Prefill the query (and direction) without searching."""
        self.query_edit.blockSignals(True)
        self.query_edit.setText(query)
        self.query_edit.blockSignals(False)
        index = self.direction_box.findData(direction)
        if index >= 0:
            self.direction_box.setCurrentIndex(index)

    def focus_search(self) -> None:
        """Focus the query field (F3 with nothing selected)."""
        self.query_edit.setFocus()
        self.query_edit.selectAll()

    # -- search -----------------------------------------------------------
    def _on_filter_changed(self, *_args) -> None:
        if self.query_edit.text().strip():
            self.search()

    def _invalidate_search(self, *_args) -> None:
        """Drop the in-flight search and go back to the idle state.

        ``search()`` disables the button and writes "正在检索语料…"; a task switch
        or an edited query invalidates that run, so the panel must not stay stuck
        on a spinner that will never finish (CX-81 blocker 3).
        """
        self._generation += 1
        self._items = []
        self._total = 0
        self.search_button.setEnabled(True)
        self.status_label.setText(i18n.tr(IDLE_HINT))
        self._render_results([])

    def search(self, *, sync: bool = False) -> None:
        """Run the search.  Async by default; ``sync=True`` is for tests."""
        query = self.query_edit.text().strip()
        self._generation += 1
        generation = self._generation
        if not query:
            self._items = []
            self._total = 0
            self._render_results([])
            self.status_label.setText(i18n.tr(IDLE_HINT))
            return

        direction = self.direction_box.currentData() or "source"
        sort_by = self.sort_box.currentData() or "relevance"
        self.status_label.setText(i18n.tr('正在检索语料…'))
        self.search_button.setEnabled(False)

        # The worker reads this snapshot only: switching tasks while a search is
        # queued must not change what the queued search reads, and no widget
        # field may be touched off the GUI thread.
        state = dict(self._state or {})
        if "pairs" in state:
            state["pairs"] = [dict(pair) for pair in state["pairs"]]
        context = {"state": state, "project_id": self._project_id,
                   "tm": self._tm, "extra_jobs": self._extra_jobs}

        def done(results):
            if generation == self._generation:
                self._on_search_done(results, query)

        def failed(message, detail):
            if generation == self._generation:
                self._on_search_error(message)

        if sync:
            done(self._run_search(query, direction, sort_by, context))
        else:
            self._runner.submit(self._run_search, query, direction, sort_by,
                                context, on_done=done, on_error=failed,
                                label="concordance_search")

    @staticmethod
    def _run_search(query: str, direction: str, sort_by: str,
                    context: dict) -> concordance.ConcordanceReport:
        # The report carries the true hit count: the engine truncates at
        # ``limit``, and the status line must say 2,000, not 500.
        return concordance.search_concordance_report(
            query, direction=direction, **context, sort_by=sort_by)

    def _on_search_done(self, report, query: str) -> None:
        self.search_button.setEnabled(True)
        # Accept a bare list too (older callers / tests): then the shown count is
        # all the caller knows about.
        warnings: list[str] = []
        if isinstance(report, concordance.ConcordanceReport):
            items, total = report.items, report.total
            warnings = [str(item).strip() for item in report.warnings if str(item).strip()]
        else:
            items, total = list(report), len(report)
        self._items = list(items)
        self._total = int(total)
        shown = min(self._total, len(self._items), RENDER_LIMIT)
        if not self._total:
            text = i18n.tr('未找到与「{v0}」相关的双语语料', v0=query)
        elif self._total > shown:
            text = i18n.tr('找到 {v0} 条匹配结果（显示前 {v1} 条）',
                           v0=self._total, v1=shown)
        else:
            text = i18n.tr('找到 {v0} 条匹配结果', v0=self._total)
        # Engine warning text, not a new catalog key: a corrupt TM must stay
        # visible on the status line without touching locale files.
        if warnings:
            text = f"{text} {' '.join(warnings)}"
        self.status_label.setText(text)
        self._render_results(self._items)

    def _on_search_error(self, message: str) -> None:
        self.search_button.setEnabled(True)
        self._items = []
        self._total = 0
        self._render_results([])
        self.status_label.setText(i18n.tr('检索失败：{v0}', v0=message))

    # -- rendering --------------------------------------------------------
    def _render_results(self, results) -> None:
        _clear_layout(self.results_layout)
        tokens = _tokens()
        for item in list(results)[:RENDER_LIMIT]:
            self.results_layout.addWidget(self._create_result_card(item, tokens))
        if not results:
            empty = QLabel(i18n.tr(IDLE_HINT), objectName="hint")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignTop)
            self.results_layout.addWidget(empty)
        self.results_layout.addStretch(1)

    def _create_result_card(self, item: concordance.ConcordanceItem,
                            tokens: Dict[str, str]) -> Card:
        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["sm"],
                                  theme_module.SPACE["md"], theme_module.SPACE["sm"])
        layout.setSpacing(theme_module.SPACE["xs"])

        # The same tokens the source panel uses for search matches: the
        # concordance highlight must look like the rest of the app's "this is
        # your keyword" marks, in both themes.
        highlight = tokens.get("highlight-bg") or tokens.get("accent-soft") or "transparent"
        # The dark theme's highlight background is bright, so `inherit` (light
        # text) loses contrast; the inc token is the pair the source panel uses.
        highlight_ink = tokens.get("highlight-ink") or tokens.get("text-primary", "inherit")
        for text, spans, color in (
            (item.source, item.source_highlights, tokens.get("text-primary", "inherit")),
            (item.target, item.target_highlights, tokens.get("text-secondary", "inherit")),
        ):
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setWordWrap(True)
            label.setText(
                f"<div style='color: {color}; line-height: 1.4;'>"
                f"{highlight_html(text, spans, highlight, highlight_ink)}</div>")
            layout.addWidget(label)

        # Badges get their own line and the actions the next one: long
        # translations (English/German card text) must never push the buttons
        # out of the panel's default width.
        meta_holder, meta = _row(theme_module.SPACE["xs"])
        meta.addWidget(QLabel(origin_label(item), objectName="keyHint"))
        meta.addWidget(QLabel(
            i18n.tr('已审校') if item.reviewed else i18n.tr('未审校'),
            objectName="keyHint"))
        stamp = _stamp(item.updated_at)
        if stamp:
            meta.addWidget(QLabel(stamp, objectName="hint"))
        meta.addStretch(1)
        layout.addWidget(meta_holder)

        actions_holder, actions = _row(theme_module.SPACE["xs"])
        actions.addStretch(1)
        current_job = str((self._state or {}).get("job_id") or "")
        if item.segment_index >= 0 and item.job_id in ("", current_job):
            locate = QPushButton(i18n.tr('定位到段'))
            locate.setObjectName("linkButton")
            locate.setToolTip(i18n.tr('在工作台中定位到对应段落（第 {v0} 段）',
                                      v0=item.segment_index + 1))
            locate.clicked.connect(
                lambda _checked=False, j=item.job_id, s=item.segment_index:
                self.navigateRequested.emit(j, s))
            actions.addWidget(locate)

        insert = QPushButton(i18n.tr('插入译文'))
        style_module.set_button(insert, "secondary")
        insert.setToolTip(i18n.tr('插入译文到当前编辑框光标处'))
        insert.clicked.connect(
            lambda _checked=False, t=item.target: self.insertRequested.emit(t))
        actions.addWidget(insert)
        layout.addWidget(actions_holder)
        return card

    # -- introspection (tests, accessibility) -----------------------------
    def items(self) -> List[concordance.ConcordanceItem]:
        """The hits currently shown (all of them, not only the rendered ones)."""
        return list(self._items)

    def result_count(self) -> int:
        return self._total

    def shortcut_text(self) -> str:
        return components.key_hint_text("concordance")
