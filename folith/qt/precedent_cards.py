"""Prepare page: project translation judgments to carry into a new task (#979 C4).

The page only selects judgments; writing happens once when 「开始翻译」 is
pressed.  Listing runs on a background thread and stale results from a previous
task/language/project are dropped.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget,
)

from folith.application import precedents as _precedents
from folith.engine import projects as _projects_engine
from folith.textual import text_direction
from . import adapter, i18n, icons, style as style_module, theme as theme_module
from .workers import TaskRunner

MAX_VISIBLE = 4


def _task_matches(job_id: str, target_lang=None, source_lang=None,
                  project_id=None) -> list:
    kwargs = {"target_lang": target_lang, "source_lang": source_lang}
    if project_id is not None:
        kwargs["project_id"] = project_id
    return _precedents.matches_for_task(job_id, **kwargs)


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
        return "" if not job_id else i18n.tr('《{v0}》', v0=job_id)
    if text.startswith("《") and text.endswith("》"):
        return text
    return i18n.tr('《{v0}》', v0=text)


def _source_word(entry: dict) -> str:
    keys = [str(key) for key in entry.get("member_keys") or [] if str(key or "").strip()]
    if keys:
        return " / ".join(keys)
    return str(entry.get("source_title") or "")


def _is_split(entry: dict) -> bool:
    return bool(entry.get("keep_variants") or entry.get("contextual_variants"))


def _dir_label(label: QLabel, text: str) -> None:
    """Keep the text's own writing direction but align the column cell left.

    RTL content (Arabic etc.) must keep RightToLeft as its base direction for
    shaping/order, yet start right beside the row label in column two instead of
    floating to the far right edge of the card.
    """
    rtl = text_direction(text) == "rtl"
    label.setLayoutDirection(
        Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft
                       | Qt.AlignmentFlag.AlignAbsolute
                       | Qt.AlignmentFlag.AlignTop)


def _content_label(text: str, role: str = "body", *, bold: bool = False,
                   wrap: bool = True, parent: QWidget | None = None) -> QLabel:
    label = QLabel(str(text or ""), parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setMinimumWidth(0)
    style_module.set_text_role(label, role)
    if bold:
        font = label.font()
        font.setWeight(font.Weight.DemiBold)
        label.setFont(font)
    _dir_label(label, str(text or ""))
    label.setToolTip(str(text or ""))
    return label


def _ui_label(text: str, role: str = "meta", *, wrap: bool = True,
              parent: QWidget | None = None) -> QLabel:
    label = QLabel(str(text or ""), parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setMinimumWidth(0)
    style_module.set_text_role(label, role)
    label.setAlignment(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignTop)
    return label


def _elide(text: str, parent: QWidget | None = None) -> style_module.ElideLabel:
    label = style_module.ElideLabel(str(text or ""), parent=parent)
    style_module.set_text_role(label, "meta")
    label.setAlignment(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter)
    return label


class _ConflictBox(QFrame):
    """锁定术语冲突提示：警告浅底 + 一句原因 + 去改术语。"""

    def __init__(self, text: str, button_text: str, on_action,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        self.setMinimumWidth(0)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 7, 7, 7)
        row.setSpacing(10)
        icon = icons.IconLabel("alert", 16, "warning", parent=self)
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        self.label = style_module.ParagraphLabel(text, line_height=style_module.NOTICE_LINE_HEIGHT)
        self.label.setObjectName("")
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.label, 1)
        self.action_button = QPushButton(button_text, self)
        style_module.set_button(self.action_button, "secondary", small=True)
        self.action_button.setAccessibleName(button_text)
        self.action_button.clicked.connect(on_action)
        row.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        colour = theme_module.qcolor(tokens["warning"])
        colour.setAlphaF(0.11)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour)
        painter.drawRoundedRect(self.rect(), 8, 8)
        painter.end()
        super().paintEvent(event)


class PrecedentCard(QWidget):
    """One project judgment: checkbox, meanings/cues/rejected/rationale, source."""

    toggled = Signal(str, bool)
    decideRequested = Signal(str)
    termEditRequested = Signal(str)

    def __init__(self, match: dict, *, checked: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.match = dict(match or {})
        self.key = str(self.match.get("key") or "")
        self.project_key_provider = None
        self.entry = dict(self.match.get("precedent") or {})
        self.term_conflicts = list(self.match.get("term_conflicts") or [])
        self.segments = list(self.match.get("segments") or [])
        self.setObjectName("precedentCard")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 11, 0, 12)
        row.setSpacing(10)
        self.checkbox = style_module.CheckBox("", self)
        self.checkbox.setProperty("iconOnly", "true")
        self.checkbox.setFixedSize(20, 20)
        self.checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.checkbox.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        word = _source_word(self.entry)
        self.word_label = word
        self.checkbox.setAccessibleName(
            i18n.tr('沿用「{v0}」的判断', v0=word) if word
            else i18n.tr('沿用这条判断'))
        self.checkbox.setToolTip(self.checkbox.accessibleName())
        self.checkbox.setChecked(bool(checked) and not self.term_conflicts)
        if self.term_conflicts:
            self.checkbox.setEnabled(False)
        row.addWidget(self.checkbox, 0, Qt.AlignmentFlag.AlignTop)
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(3)
        row.addLayout(content, 1)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.title_label = _content_label(word, "name", bold=True, parent=self)
        header.addWidget(self.title_label, 1)
        mode_text = i18n.tr('分译') if _is_split(self.entry) else i18n.tr('统一')
        self.mode_label = _ui_label(mode_text, "meta", wrap=False, parent=self)
        self.mode_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        header.addWidget(self.mode_label, 0, Qt.AlignmentFlag.AlignTop)
        count_text = i18n.tr_n('本书 {v0} 段', len(self.segments), v0=len(self.segments))
        self.count_label = _ui_label(count_text, "meta", wrap=False, parent=self)
        self.count_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight
                                      | Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.count_label, 0, Qt.AlignmentFlag.AlignTop)
        content.addLayout(header)

        self.detail_grid = QGridLayout()
        self.detail_grid.setContentsMargins(0, 0, 0, 0)
        self.detail_grid.setHorizontalSpacing(10)
        self.detail_grid.setVerticalSpacing(1)
        self.detail_grid.setColumnStretch(1, 1)
        content.addLayout(self.detail_grid)
        self._row = 0
        self._build_rows()

        self.conflict_box: _ConflictBox | None = None
        if self.term_conflicts:
            source, target = self.term_conflicts[0]
            message = i18n.tr('术语表里已锁定为「{v0}」，两边不一样。先改术语才能沿用。',
                              v0=target)
            self.conflict_box = _ConflictBox(
                message, i18n.tr('去改术语'),
                lambda: self.termEditRequested.emit(self.key), self)
            self.conflict_box.setToolTip(message)
            self.checkbox.setToolTip(message)
            content.addWidget(self.conflict_box)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 4, 0, 0)
        footer.setSpacing(10)
        title = str(self.entry.get("source_title") or "")
        when = _format_when(self.entry.get("confirmed_at"))
        book = _book_display(title, str(self.entry.get("source_job_id") or ""))
        source_text = " · ".join(part for part in (book, when) if part)
        self.source_label = _elide(source_text, self)
        self.source_label.setVisible(bool(source_text))
        footer.addWidget(self.source_label, 1)
        self.decide_button = QPushButton(i18n.tr('另作决定'), self)
        style_module.set_button(self.decide_button, "plain", small=True)
        self.decide_button.setAccessibleName(i18n.tr('另作决定'))
        self.decide_button.clicked.connect(lambda: self.decideRequested.emit(self.key))
        self.decide_button.setVisible(bool(self.match.get("task_has_cards")))
        footer.addWidget(self.decide_button, 0, Qt.AlignmentFlag.AlignVCenter)
        content.addLayout(footer)

        self.error_label = QLabel("", self)
        self.error_label.setObjectName("statusWarn")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        content.addWidget(self.error_label)
        content.addStretch(1)
        self.content_layout = content

        self.checkbox.toggled.connect(
            lambda checked: self.toggled.emit(self.key, checked))
        self.decideRequested.connect(self._on_decide)
        self.termEditRequested.connect(self._on_term_edit)

    def _add_detail(self, label_widget: QWidget, value_widget: QWidget) -> None:
        self.detail_grid.addWidget(label_widget, self._row, 0, Qt.AlignmentFlag.AlignTop)
        self.detail_grid.addWidget(value_widget, self._row, 1, Qt.AlignmentFlag.AlignTop)
        self._row += 1

    def _literal_label(self, text: str) -> QLabel:
        label = _ui_label(text, "meta", wrap=False, parent=self)
        label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        return label

    def _build_rows(self) -> None:
        entry = self.entry
        variants = list(entry.get("contextual_variants") or [])
        if _is_split(entry) and variants:
            rows_data = []
            max_width = 0
            for variant in variants:
                target = str(variant.get("target") or "").strip()
                if not target:
                    continue
                target_label = _content_label(target, "body", bold=True, parent=self)
                max_width = max(
                    max_width,
                    target_label.fontMetrics().horizontalAdvance(target) + 2)
                cues = [str(cue).strip() for cue in variant.get("context_cues") or []
                        if str(cue).strip()]
                parts = []
                if cues:
                    parts.append(i18n.tr('见到 {v0}', v0=i18n.list_separator().join(cues)))
                rationale = str(variant.get("rationale") or "").strip()
                if rationale:
                    parts.append(rationale)
                if not parts:
                    sense = str(variant.get("sense_label") or "").strip()
                    if sense:
                        parts.append(sense)
                rows_data.append((target_label, "\n".join(parts)))
            column_width = max(24, min(150, max_width))
            for target_label, value_text in rows_data:
                target_label.setFixedWidth(column_width)
                target_label.setSizePolicy(QSizePolicy.Policy.Fixed,
                                           QSizePolicy.Policy.Preferred)
                self._add_detail(
                    target_label, _content_label(value_text, "meta", parent=self))
        else:
            target = str(entry.get("preferred_target") or "").strip()
            if target:
                self._add_detail(self._literal_label(i18n.tr('译名')),
                                 _content_label(target, "body", bold=True, parent=self))
        for alt in entry.get("rejected_alternatives") or []:
            if not isinstance(alt, dict):
                continue
            rejected = str(alt.get("target") or "").strip()
            reason = str(alt.get("reason") or "").strip()
            if not rejected and not reason:
                continue
            text = rejected if not reason else (
                f"{rejected}{i18n.pair_separator()}{reason}" if rejected else reason)
            self._add_detail(self._literal_label(i18n.tr('不用')),
                             _content_label(text, "body", parent=self))
        note = str(entry.get("note") or "").strip() or str(entry.get("scope_note") or "").strip()
        if note:
            self._add_detail(self._literal_label(i18n.tr('理由')),
                             _content_label(note, "body", parent=self))

    def _on_decide(self, _key: str) -> None:
        window = self.window()
        if window is None:
            return
        from .concept_dialog import open_concept_workflow
        try:
            open_concept_workflow(window)
        except Exception as exc:  # noqa: BLE001 - report, never silently swallow
            reporter = getattr(window, "_failure", None)
            if callable(reporter):
                reporter(i18n.tr('译名判断'), str(exc))
                return
            raise

    def _on_term_edit(self, _key: str) -> None:
        window = self.window()
        if window is None:
            return
        provider = self.project_key_provider
        project_key = provider() if callable(provider) else "unsorted"
        manage = getattr(window, "manage_projects", None)
        if callable(manage):
            manage()
        projects_view = getattr(window, "projects", None)
        if projects_view is None or not project_key:
            return
        opener = getattr(projects_view, "open_project_terms", None)
        if callable(opener):
            opener(project_key)
            return
        select = getattr(projects_view, "select", None)
        if callable(select):
            select(project_key)
        tab_bar = getattr(projects_view, "tab_bar", None)
        setter = getattr(tab_bar, "set_value", None) if tab_bar is not None else None
        if callable(setter):
            setter("terms")
        changed = getattr(projects_view, "_tab_changed", None)
        if callable(changed):
            changed("terms")

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setPen(theme_module.qcolor(tokens["border-hairline"]))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        painter.end()

    def set_error(self, message: str) -> None:
        text = str(message or "").strip()
        self.error_label.setText(text)
        self.error_label.setVisible(bool(text))

    def clear_error(self) -> None:
        self.set_error("")

    def set_checked(self, checked: bool, *, emit: bool = False) -> None:
        was = self.checkbox.blockSignals(True)
        self.checkbox.setChecked(bool(checked))
        self.checkbox.blockSignals(was)
        if emit and not self.term_conflicts:
            self.toggled.emit(self.key, bool(checked))


class PrecedentCardsPanel(QWidget):
    """「上次的判断」: matching, cards, selection and batch adoption at start."""

    selectionChanged = Signal(int)
    termEditRequested = Signal(str)

    def __init__(self, setup_panel: QWidget | None = None) -> None:
        super().__init__(setup_panel)
        self._setup_panel = setup_panel
        self._view: Dict[str, Any] = {}
        self._job_id = ""
        self._matches: List[dict] = []
        self._matches_by_key: Dict[str, dict] = {}
        self._selected_keys: set[str] = set()
        self._cards: Dict[str, PrecedentCard] = {}
        self.cards = self._cards
        self.card_widgets: List[PrecedentCard] = []
        self._expanded = False
        self._generation = 0
        self._active_key = None
        self._loading = False
        self._loaded = False
        self._bound = None
        self._runner = TaskRunner(self, max_threads=2)
        self.setObjectName("transparent")
        self.setMinimumWidth(0)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 16, 0, 0)
        root.setSpacing(0)
        self.header = QWidget(self)
        self.header.setObjectName("transparent")
        head = QHBoxLayout(self.header)
        head.setContentsMargins(0, 0, 0, 6)
        head.setSpacing(8)
        self.title_label = QLabel(i18n.tr('上次的判断'))
        self.title_label.setObjectName("groupHeader")
        head.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hint_label = _ui_label(i18n.tr('勾选后，这本书照着做；不勾就不用'),
                                    "meta", wrap=False)
        head.addWidget(self.hint_label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.more_button = QPushButton("")
        style_module.set_button(self.more_button, "plain", small=True)
        self.more_button.setAccessibleName("")
        self.more_button.clicked.connect(self._toggle_expanded)
        self.more_button.hide()
        head.addWidget(self.more_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(self.header)

        self.body = QWidget(self)
        self.body.setObjectName("transparent")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(0)
        root.addWidget(self.body)
        self.setVisible(False)

    # ---------------- 对外状态 ----------------
    def selected_keys(self) -> List[str]:
        order = [str(match.get("key") or "") for match in self._matches]
        return [key for key in order if key in self._selected_keys]

    def selected_count(self) -> int:
        return len(self.selected_keys())

    def matches(self) -> List[dict]:
        return list(self._matches)

    def load(self, view: dict) -> None:
        """由准备页在 ``TaskSetupPanel.load`` 里调用；只存视图，不读盘。"""
        view = dict(view or {})
        self._view = view
        self._bind_setup_panel()
        job_id = str(view.get("job_id") or "")
        started = bool(view.get("started"))
        if job_id != self._job_id:
            self._job_id = job_id
            self._selected_keys = set()
            self._expanded = False
            self._matches = []
            self._matches_by_key = {}
            self._cards = {}
            self.card_widgets = []
            self._loaded = False
            self._loading = False
            self._active_key = None
            self._generation += 1
            self._render()
            self._sync_footer()
        if not job_id or started:
            self._generation += 1
            self._matches = []
            self._matches_by_key = {}
            self._cards = {}
            self.card_widgets = []
            self._selected_keys = set()
            self._loading = False
            self._loaded = False
            self._active_key = None
            self._render()
            self._sync_footer()
            return
        self._request_if_needed()

    def refresh(self) -> None:
        if not self._job_id or bool(self._view.get("started")):
            return
        self._start_request(clear_cards=True)

    def adopt_selected(self, job_id: str, *, target_lang=None,
                       source_lang=None) -> List[str]:
        """Click-time batch adoption; raises adapter.AdapterError and marks the card."""
        for card in self._cards.values():
            card.clear_error()
        keys = self.selected_keys()
        if not keys:
            return []
        if self._job_id and str(job_id) != self._job_id:
            return []
        context = self._context()
        target = (str(target_lang) if target_lang is not None
                  else str(context.get("target_lang") or ""))
        source = (str(source_lang) if source_lang is not None
                  else str(context.get("source_lang") or ""))
        try:
            adopted = _precedents.adopt_many(
                job_id, keys, target_lang=target, source_lang=source)
        except _precedents.AdoptError as exc:
            message = self._adopt_error_text(exc)
            key = str(exc.key or keys[0])
            if str(getattr(exc, "code", "") or "") in (
                    "save_failed", "running", "project_changed"):
                for item_key in keys:
                    self._show_adopt_error(item_key, message)
            else:
                self._show_adopt_error(key, message)
            raise adapter.AdapterError(message) from exc
        except Exception as exc:  # noqa: BLE001 - surface on the selected card
            message = i18n.tr('沿用判断失败：{v0}',
                              v0=i18n.tr_dynamic(str(exc) or type(exc).__name__))
            self._show_adopt_error(keys[0], message)
            raise adapter.AdapterError(message) from exc
        adopted_set = set(adopted or ())
        if adopted_set:
            self._selected_keys -= adopted_set
            self._matches = [match for match in self._matches
                             if str(match.get("key") or "") not in adopted_set]
            self._matches_by_key = {
                str(match.get("key") or ""): match for match in self._matches}
            self._cards = {}
            self.card_widgets = []
            self._render()
            self._sync_footer()
            self.selectionChanged.emit(self.selected_count())
        return list(adopted or ())

    def _adopt_error_text(self, exc: "_precedents.AdoptError") -> str:
        code = str(getattr(exc, "code", "") or "")
        params = dict(getattr(exc, "params", {}) or {})
        if code == "term_conflict":
            return i18n.tr('术语表里已锁定为「{v0}」，两边不一样。先改术语才能沿用。',
                           v0=str(params.get("target") or ""))
        if code == "missing":
            return i18n.tr('这条判断已经不适用，请重新打开。')
        if code == "duplicate_word":
            return i18n.tr('同一个词只能沿用一条判断，请取消其中一条。')
        if code == "running":
            return i18n.tr('任务仍在执行，请等待后台处理结束')
        if code == "project_changed":
            return i18n.tr('任务所属项目刚发生变化，请重新打开后再沿用。')
        if code == "save_failed":
            return i18n.tr('沿用判断失败：{v0}',
                           v0=i18n.tr_dynamic(str(params.get("detail") or exc)))
        return i18n.tr_dynamic(str(exc))

    def _show_adopt_error(self, key: str, message: str) -> None:
        if key not in self._cards and any(
                str(match.get("key") or "") == key for match in self._matches):
            self._expanded = True
            self._render()
        card = self._cards.get(key)
        if card is None and self._cards:
            card = next(iter(self._cards.values()))
        if card is not None:
            card.set_error(message)

    # ---------------- 上下文与后台匹配 ----------------
    def _bind_setup_panel(self) -> None:
        panel = self._setup_panel
        if panel is None or self._bound is panel:
            return
        self._bound = panel
        for box, signal_name in (
                (getattr(panel, "target_box", None), "currentTextChanged"),
                (getattr(panel, "source_box", None), "currentIndexChanged"),
                (getattr(panel, "project_box", None), "currentIndexChanged")):
            if box is not None and hasattr(box, signal_name):
                getattr(box, signal_name).connect(self._context_changed)

    def _context(self) -> Dict[str, Any]:
        panel = self._setup_panel
        view = self._view
        job_id = str(view.get("job_id") or "")
        if panel is not None and hasattr(panel, "target_box"):
            target = str(panel.target_box.currentText() or "").strip()
            source = str(panel.source_box.currentData() or "")
            raw_project = panel.project_box.currentData()
            saved_project = view.get("project_id")
        else:
            target = str(view.get("target_lang") or "")
            source = str(view.get("source_lang") or "")
            raw_project = view.get("project_id")
            saved_project = raw_project
        saved_id = _projects_engine.resolved_project_id({"project_id": saved_project})
        selected_id = _projects_engine.resolved_project_id({"project_id": raw_project})
        override = None if selected_id == saved_id else selected_id
        return {"job_id": job_id, "target_lang": target, "source_lang": source,
                "project_id": override}

    @staticmethod
    def _context_key(context: Dict[str, Any]) -> tuple:
        return (str(context.get("job_id") or ""),
                str(context.get("target_lang") or ""),
                str(context.get("source_lang") or ""),
                str(context.get("project_id") or ""))

    def _context_changed(self, *_args) -> None:
        panel = self._setup_panel
        if panel is not None and getattr(panel, "_loading", False):
            return
        if not self._job_id or bool(self._view.get("started")):
            return
        context = self._context()
        key = self._context_key(context)
        if key == self._active_key:
            return
        self._start_request(context=context, clear_cards=True)

    def _request_if_needed(self) -> None:
        context = self._context()
        key = self._context_key(context)
        if key == self._active_key and (self._loading or self._loaded):
            return
        self._start_request(context=context, clear_cards=True)

    def _start_request(self, *, context: Dict[str, Any] | None = None,
                       clear_cards: bool = False) -> None:
        context = context or self._context()
        key = self._context_key(context)
        self._generation += 1
        generation = self._generation
        self._active_key = key
        self._loading = True
        self._loaded = False
        if clear_cards:
            self._matches = []
            self._matches_by_key = {}
            self._cards = {}
            self.card_widgets = []
        self._render()
        job_id = str(context.get("job_id") or "")
        target = str(context.get("target_lang") or "")
        source = str(context.get("source_lang") or "")
        project = context.get("project_id")
        self._runner.submit(
            _task_matches, job_id,
            target_lang=target, source_lang=source, project_id=project,
            on_done=lambda rows, g=generation, k=key, j=job_id: self._matches_done(
                g, k, j, rows, ""),
            on_error=lambda message, _detail, g=generation, k=key, j=job_id: self._matches_done(
                g, k, j, None, str(message or "")),
            label="precedent-cards",
        )

    def _matches_done(self, generation: int, key: tuple, job_id: str,
                      rows, error: str) -> None:
        if generation != self._generation or key != self._active_key:
            return
        if job_id != self._job_id:
            return
        try:
            current_key = self._context_key(self._context())
        except Exception:  # noqa: BLE001 - panel tearing down
            return
        if current_key != key:
            return
        self._loading = False
        self._loaded = True
        if error:
            self._matches = []
            self._matches_by_key = {}
            self._selected_keys = set()
        else:
            self._matches = [dict(row) for row in (rows or []) if isinstance(row, dict)]
            self._matches_by_key = {
                str(match.get("key") or ""): match for match in self._matches}
            valid = {str(match.get("key") or "") for match in self._matches
                     if not match.get("term_conflicts")}
            self._selected_keys &= valid
        self._cards = {}
        self.card_widgets = []
        self._render()
        self._sync_footer()
        self.selectionChanged.emit(self.selected_count())

    # ---------------- 渲染与选择 ----------------
    def _clear_body(self) -> None:
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _render(self) -> None:
        self._clear_body()
        self._cards = {}
        self.card_widgets = []
        if not self._matches:
            self.setVisible(False)
            self.more_button.hide()
            return
        self.setVisible(True)
        self.header.setVisible(True)
        self.hint_label.setVisible(True)
        visible = self._matches if self._expanded else self._matches[:MAX_VISIBLE]
        holder = QWidget(self.body)
        holder.setObjectName("transparent")
        holder.setMinimumWidth(0)
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        line = QFrame(holder)
        line.setObjectName("hairline")
        line.setFixedHeight(1)
        box.addWidget(line)
        cols = 1 if len(visible) == 1 else 2
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(26)
        grid.setVerticalSpacing(0)
        for column in range(cols):
            grid.setColumnStretch(column, 1)
        for index, match in enumerate(visible):
            key = str(match.get("key") or "")
            card = PrecedentCard(match, checked=key in self._selected_keys,
                                 parent=holder)
            card.project_key_provider = self._selected_project_key
            card.toggled.connect(self._card_toggled)
            card.termEditRequested.connect(self._term_edit_requested)
            grid.addWidget(card, index // cols, index % cols)
            self.card_widgets.append(card)
            self._cards[key] = card
        box.addLayout(grid)
        if len(self._matches) > MAX_VISIBLE:
            hidden = len(self._matches) - len(visible)
            if self._expanded:
                text = i18n.tr('收起')
                icon_name = "chevron-up"
            else:
                text = i18n.tr('还有 {v0} 条', v0=hidden)
                icon_name = "chevron-down"
            self.more_button.setText(text)
            self.more_button.setAccessibleName(text)
            style_module.set_button_icon(self.more_button, icon_name, 13)
            self.more_button.show()
        else:
            self.more_button.hide()
        self.body_layout.addWidget(holder)

    def _toggle_expanded(self) -> None:
        self._expanded = not self._expanded
        self._render()

    def _card_toggled(self, key: str, checked: bool) -> None:
        card = self._cards.get(key)
        if card is None:
            return
        if card.term_conflicts:
            card.set_checked(False)
            return
        if checked:
            forms = {str(form).casefold()
                     for form in card.entry.get("member_keys") or []
                     if str(form).strip()}
            for other_key in list(self._selected_keys):
                if other_key == key:
                    continue
                other = self._matches_by_key.get(other_key) or {}
                entry = other.get("precedent") or {}
                other_forms = {str(form).casefold()
                               for form in entry.get("member_keys") or []
                               if str(form).strip()}
                if forms & other_forms:
                    self._selected_keys.discard(other_key)
                    other_card = self._cards.get(other_key)
                    if other_card is not None:
                        other_card.set_checked(False)
                        other_card.clear_error()
            self._selected_keys.add(key)
            card.clear_error()
        else:
            self._selected_keys.discard(key)
            card.clear_error()
        self._sync_footer()
        self.selectionChanged.emit(self.selected_count())

    def _selected_project_key(self) -> str:
        panel = self._setup_panel
        view = self._view if isinstance(self._view, dict) else {}
        picker = getattr(panel, "project_box", None) if panel is not None else None
        if picker is not None and getattr(picker, "count", lambda: 0)() > 0:
            raw = picker.currentData()
        else:
            raw = view.get("project_id")
        resolved = _projects_engine.resolved_project_id({"project_id": raw})
        if not resolved or _projects_engine.is_system_project_id(resolved):
            return "unsorted"
        return resolved

    def _term_edit_requested(self, key: str) -> None:
        self.termEditRequested.emit(key)

    def _sync_footer(self) -> None:
        panel = self._setup_panel
        bar = getattr(panel, "footer_bar", None) if panel is not None else None
        label = getattr(bar, "precedent_label", None)
        if label is None:
            return
        count = self.selected_count()
        text = i18n.tr_n('沿用 {v0} 条判断', count, v0=count) if count else ""
        label.setText(text)
        label.setVisible(bool(text))
