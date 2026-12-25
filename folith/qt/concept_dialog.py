"""Concept decision dialog (「译名判断」) in the shared Qt client (#976).

The dialog only renders: the opening view, context analysis, preview checks and
saves run on the window's background runner through
:mod:`folith.application.concept_dialog_data`.  Unsaved edits are kept in the
widgets until 「保存」; closing with changes asks first.
"""
from __future__ import annotations

import html
import re
import weakref

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QTableWidget, QTableWidgetItem,
    QToolButton, QVBoxLayout, QWidget,
)
from PySide6.QtWidgets import QMenu

from shiboken6 import Shiboken

from folith.application import concept_dialog_data as _backend
from . import i18n, icons, style, theme
from .contextual_variants_editor import (
    UnifiedEditor, VariantTable, looks_rtl,
)

MAX_PREVIEW_ROWS = 4


def _tokens() -> dict:
    return theme.tokens(style.current_theme())


def _stylesheet() -> str:
    t = _tokens()
    return f"""
QDialog#conceptDialog {{ background: {t['bg-page']}; }}
QFrame#conceptHeader {{
    background: transparent; border: none;
    border-bottom: 1px solid {t['border-subtle']};
}}
QLabel#conceptTitle {{
    font-size: 19px; font-weight: 600; color: {t['text-primary']};
}}
QLabel#conceptMeta {{
    font-size: 12px; color: {t['text-muted']};
}}
QLabel#conceptPage {{ font-size: 12px; color: {t['text-secondary']}; }}
QWidget#conceptBody {{ background: transparent; }}
QScrollArea#conceptScroll {{ background: transparent; border: none; }}
QFrame#conceptFooter {{
    background: transparent; border: none;
    border-top: 1px solid {t['border-subtle']};
}}
QLabel#conceptColumnLabel {{ font-size: 12px; color: {t['text-muted']}; }}
QLabel#conceptCountLabel {{ font-size: 12px; color: {t['text-secondary']}; }}
QFrame#conceptVariantHeader {{ background: transparent; border: none; }}
QFrame#conceptVariantRow {{
    background: transparent; border: none; border-radius: 9px;
    border-bottom: 1px solid {t['border-hairline']};
}}
QFrame#conceptVariantRow[active="true"] {{
    background: {t['bg-surface-sunken']}; border-bottom-color: transparent;
}}
QFrame#conceptCell {{ background: transparent; border: 1px solid transparent; border-radius: 7px; }}
QFrame#conceptVariantRow[active="true"] QFrame#conceptCell {{
    background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
}}
QPlainTextEdit#conceptField {{
    background: transparent; border: none; padding: 0px;
    color: {t['text-primary']}; font-size: 13px;
}}
QPlainTextEdit#conceptField:focus {{ background: transparent; border: none; }}
QLineEdit#conceptCueInput {{
    background: transparent; border: none; padding: 1px 4px;
    min-height: 24px; color: {t['text-primary']}; font-size: 13px;
}}
QLineEdit#conceptCueInput:focus {{ border: none; }}
QFrame#conceptCue {{ background: {t['bg-surface-sunken']}; border-radius: 6px; }}
QLabel#conceptCueLabel {{ font-size: 12px; color: {t['text-primary']}; }}
QToolButton#conceptCueRemove {{
    border: none; background: transparent; padding: 0px;
    min-width: 16px; max-width: 16px; min-height: 16px; max-height: 16px;
}}
QPushButton#conceptAddText {{
    background: transparent; border: none; padding: 2px 5px; min-height: 22px;
    color: {t['accent']}; font-size: 12px;
}}
QLabel#conceptSuggestionBadge {{
    font-size: 11px; font-weight: 600; color: {t['accent']};
    background: {t['accent-soft']}; border-radius: 5px; padding: 0px 5px;
}}
QToolButton#conceptDelete {{
    border: none; background: transparent; padding: 0px;
    min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px;
}}
QToolButton#conceptDelete:hover {{ background: {t['bg-hover']}; border-radius: 6px; }}
QToolButton#conceptRejectedRemove {{
    border: none; background: transparent; padding: 0px;
}}
QToolButton#conceptRejectedRemove:hover {{
    background: {t['bg-hover']}; border-radius: 5px;
}}
QLabel#conceptRejectedTitle {{ font-size: 12px; color: {t['text-muted']}; }}
QFrame#conceptRejectedRow {{ background: transparent; border: none; }}
QLineEdit#conceptRejectedTarget, QLineEdit#conceptRejectedReason {{
    background: transparent; border: none; padding: 0px 2px;
    min-height: 22px; color: {t['text-secondary']}; font-size: 12px;
}}
QLineEdit#conceptRejectedTarget:focus, QLineEdit#conceptRejectedReason:focus {{
    border: none; background: {t['bg-surface-sunken']}; border-radius: 5px;
}}
QFrame#conceptBanner {{ background: {t['accent-soft']}; border-radius: 9px; border: none; }}
QFrame#conceptBanner[tone="warning"] {{ background: {t['warning-soft']}; }}
QFrame#conceptBanner[tone="danger"] {{ background: {t['danger-soft']}; }}
QFrame#conceptBanner[tone="muted"] {{ background: {t['bg-surface-sunken']}; }}
QLabel#conceptBannerText {{ font-size: 13px; color: {t['text-primary']}; }}
QLabel#conceptBannerMeta {{ font-size: 12px; color: {t['text-secondary']}; }}
QRadioButton#conceptRadio {{
    background: {t['bg-surface-sunken']}; border-radius: 9px;
    padding: 5px 12px; color: {t['text-primary']}; font-size: 13px;
}}
QRadioButton#conceptRadio:checked {{ background: {t['bg-selected']}; font-weight: 600; }}
QLineEdit#conceptOtherTarget, QLineEdit#conceptNote {{
    background: {t['bg-surface-sunken']}; border: 1px solid {t['border-subtle']};
    border-radius: 8px; padding: 3px 9px; min-height: 24px;
    color: {t['text-primary']}; font-size: 13px;
}}
QLabel#conceptHint {{ font-size: 12px; color: {t['text-secondary']}; }}
QLabel#conceptLoadingHint {{ font-size: 13px; color: {t['text-secondary']}; }}
QLabel#conceptStatusLine {{ font-size: 12px; color: {t['text-secondary']}; }}
QFrame#conceptCountBar {{ background: {t['bg-surface-sunken']}; border-radius: 8px; border: none; }}
QPushButton#conceptCountChip, QLabel#conceptCountChip {{
    background: transparent; border: none; min-height: 26px; padding: 0px 9px;
    color: {t['text-secondary']}; font-size: 12px; border-radius: 6px;
}}
QPushButton#conceptCountChip:checked {{
    background: {t['bg-surface']}; color: {t['text-primary']}; font-weight: 600;
}}
QLabel#conceptCountChip[on="true"] {{
    background: {t['bg-surface']}; color: {t['text-primary']}; font-weight: 600;
}}
QLabel#conceptExamplesTitle {{ font-size: 13px; font-weight: 600; color: {t['text-primary']}; }}
QFrame#conceptExampleRow {{
    background: transparent; border: none;
    border-top: 1px solid {t['border-hairline']};
}}
QFrame#conceptExampleRow[first="true"] {{ border-top: none; }}
QLabel#conceptExampleNumber {{ font-size: 12px; color: {t['text-muted']}; }}
QLabel#conceptExampleSource, QLabel#conceptExampleTarget {{
    font-size: 13px; color: {t['text-primary']};
}}
QLabel#conceptStatus {{ font-size: 12px; font-weight: 600; }}
QLabel#conceptStatus[state="ok"] {{ color: {t['success']}; }}
QLabel#conceptStatus[state="bad"] {{ color: {t['danger']}; }}
QLabel#conceptStatus[state="warn"] {{ color: {t['warning']}; }}
QLabel#conceptReason {{ font-size: 12px; color: {t['text-secondary']}; }}
QLabel#conceptEmptyTitle {{
    font-size: 14px; font-weight: 600; color: {t['text-primary']};
}}
QLabel#conceptEmptyHint {{ font-size: 12px; color: {t['text-secondary']}; }}
QLabel#conceptFooterHint {{ font-size: 12px; color: {t['text-muted']}; }}
"""


def _escape(text) -> str:
    return html.escape(str(text or ""))


def _bidi(html_text: str, plain_text: str, *, right: bool = False) -> str:
    if looks_rtl(plain_text) or right:
        return f'<div dir="rtl" align="right">{html_text}</div>'
    return html_text


def _find_spans(text: str, terms) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    for term in sorted({str(item) for item in terms or () if str(item).strip()},
                       key=len, reverse=True):
        try:
            for match in re.finditer(re.escape(term), text, flags=re.IGNORECASE):
                spans.append((match.start(), match.end(), term))
        except re.error:
            continue
    spans.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected: list[tuple[int, int, str]] = []
    for start, end, term in spans:
        if any(not (end <= kept_start or start >= kept_end)
               for kept_start, kept_end, _ in selected):
            continue
        selected.append((start, end, term))
    return sorted(selected)


def _source_html(text: str, members, cues) -> str:
    tokens = _tokens()
    plain = str(text or "")
    selected: list[tuple[int, int, str, str]] = []
    for start, end, _term in _find_spans(plain, members):
        selected.append((start, end, "bold", ""))
    for start, end, _term in _find_spans(plain, cues):
        if any(not (end <= kept_start or start >= kept_end)
               for kept_start, kept_end, _kind, _ in selected):
            continue
        selected.append((start, end, "mark", ""))
    selected.sort()
    chunks: list[str] = []
    position = 0
    for start, end, kind, _ in selected:
        if start < position:
            continue
        chunks.append(_escape(plain[position:start]))
        value = _escape(plain[start:end])
        if kind == "mark":
            chunks.append(
                f'<span style="background-color:{tokens["highlight-bg"]};'
                f'color:{tokens["highlight-ink"]}; border-radius:3px;">{value}</span>')
        else:
            chunks.append(f"<b>{value}</b>")
        position = end
    chunks.append(_escape(plain[position:]))
    return _bidi("".join(chunks), plain)


def _target_html(text: str, matched, expected: str) -> str:
    tokens = _tokens()
    plain = str(text or "")
    spans = _find_spans(plain, matched) if expected else []
    if not spans:
        return _bidi(_escape(plain), plain)
    chunks: list[str] = []
    position = 0
    for start, end, _term in spans:
        chunks.append(_escape(plain[position:start]))
        chunks.append(
            f'<del style="color:{tokens["danger"]};">{_escape(plain[start:end])}</del> '
            f'<b style="color:{tokens["accent"]};">{_escape(expected)}</b>')
        position = end
    chunks.append(_escape(plain[position:]))
    return _bidi("".join(chunks), plain)


class _Banner(QFrame):
    def __init__(self, tone: str = "accent", icon_name: str = "sparkles",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptBanner")
        self.setProperty("tone", tone)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 6, 6)
        row.setSpacing(10)
        token = {"accent": "accent", "warning": "warning",
                 "danger": "danger", "muted": "text-secondary"}.get(tone, "accent")
        self.icon = icons.IconLabel(icon_name, 16, token, parent=self)
        self.text_label = QLabel("")
        self.text_label.setObjectName("conceptBannerText")
        self.text_label.setTextFormat(Qt.TextFormat.RichText)
        self.text_label.setWordWrap(True)
        self.text_label.setSizePolicy(QSizePolicy.Policy.Expanding,
                                      QSizePolicy.Policy.Preferred)
        self.meta_label = QLabel("")
        self.meta_label.setObjectName("conceptBannerMeta")
        self.meta_label.setVisible(False)
        self._buttons = QHBoxLayout()
        self._buttons.setContentsMargins(0, 0, 0, 0)
        self._buttons.setSpacing(6)
        row.addWidget(self.icon)
        row.addWidget(self.text_label, 1)
        row.addWidget(self.meta_label)
        row.addLayout(self._buttons)
        self.setVisible(False)

    def set_html(self, value: str) -> None:
        self.text_label.setText(value)

    def set_meta(self, value: str) -> None:
        self.meta_label.setText(value)
        self.meta_label.setVisible(bool(value))

    def add_button(self, text: str, slot, *, kind: str = "quiet") -> QPushButton:
        button = QPushButton(text, self)
        style.set_button(button, kind, small=True)
        button.clicked.connect(lambda _checked=False: slot())
        self._buttons.addWidget(button)
        return button


class _CountBar(QFrame):
    changed = Signal(str)

    def __init__(self, *, interactive: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("conceptCountBar")
        self._interactive = bool(interactive)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(2, 2, 2, 2)
        self._layout.setSpacing(1)
        self._buttons: list[QWidget] = []
        self._keys: dict[str, QWidget] = {}

    def set_counts(self, counts: dict, total: int, *, current_key: str = "all") -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._buttons = []
        self._keys = {}
        entries = [
            ("all", i18n.tr("全部 {v0}", v0=total)),
            ("conforms", i18n.tr("符合 {v0}", v0=int(counts.get("conforms", 0)))),
            ("conflicts", i18n.tr("不符合 {v0}", v0=int(counts.get("conflicts", 0)))),
            ("unclear", i18n.tr("条件不明 {v0}", v0=int(counts.get("unclear", 0)))),
        ]
        for key, text in entries:
            if self._interactive:
                button = QPushButton(text, self)
                button.setObjectName("conceptCountChip")
                button.setCheckable(True)
                button.setChecked(key == current_key)
                button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                button.clicked.connect(lambda _checked=False, value=key: self._pick(value))
                self._layout.addWidget(button)
                self._buttons.append(button)
                self._keys[key] = button
            else:
                label = QLabel(text, self)
                label.setObjectName("conceptCountChip")
                label.setProperty("on", "true" if key == current_key else "false")
                label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._layout.addWidget(label)
                self._keys[key] = label

    def _pick(self, key: str) -> None:
        for name, widget in self._keys.items():
            if isinstance(widget, QPushButton):
                widget.setChecked(name == key)
        self.changed.emit(key)


class _UnsavedDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("promptDialog")
        self.setWindowTitle(i18n.tr("关闭时没保存"))
        self.setModal(True)
        self.choice = "cancel"
        column = QVBoxLayout(self)
        column.setContentsMargins(24, 18, 24, 18)
        column.setSpacing(10)
        head = QHBoxLayout()
        icon = icons.IconLabel("alert", 20, "warning", parent=self)
        title = QLabel(i18n.tr("刚才的修改还没保存"), self)
        title.setObjectName("sectionTitle")
        head.addWidget(icon)
        head.addWidget(title, 1)
        column.addLayout(head)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        save = QPushButton(i18n.tr("保存"), self)
        style.set_button(save, "primary")
        save.setDefault(True)
        discard = QPushButton(i18n.tr("不保存"), self)
        style.set_button(discard, "danger")
        cancel = QPushButton(i18n.tr("取消"), self)
        style.set_button(cancel, "quiet")
        save.clicked.connect(lambda _checked=False: self._done("save"))
        discard.clicked.connect(lambda _checked=False: self._done("discard"))
        cancel.clicked.connect(lambda _checked=False: self._done("cancel"))
        buttons.addWidget(save)
        buttons.addWidget(discard)
        buttons.addWidget(cancel)
        column.addLayout(buttons)

    def _done(self, choice: str) -> None:
        self.choice = choice
        if choice == "cancel":
            self.reject()
        else:
            self.accept()

    @classmethod
    def ask(cls, parent: QWidget | None = None) -> str:
        dialog = cls(parent)
        dialog.exec()
        return dialog.choice


class _ExceptionsDialog(QDialog):
    def __init__(self, card: dict, exceptions: list[dict],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._card = card if isinstance(card, dict) else {}
        self.setWindowTitle(i18n.tr("添加段落例外"))
        self.resize(560, 360)
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(10)
        self.table = QTableWidget(0, 2, self)
        self.table.setHorizontalHeaderLabels([i18n.tr("段落"), i18n.tr("例外译名")])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setDefaultSectionSize(36)
        column.addWidget(self.table, 1)
        row = QHBoxLayout()
        add = QPushButton(i18n.tr("添加段落例外"), self)
        style.set_button(add, "secondary")
        remove = QPushButton(i18n.tr("删除例外"), self)
        style.set_button(remove, "quiet")
        add.clicked.connect(self._add_row)
        remove.clicked.connect(self._remove_row)
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        column.addLayout(row)
        actions = QHBoxLayout()
        actions.addStretch(1)
        ok = QPushButton(i18n.tr("确定"), self)
        style.set_button(ok, "primary")
        cancel = QPushButton(i18n.tr("取消"), self)
        style.set_button(cancel, "quiet")
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        actions.addWidget(ok)
        actions.addWidget(cancel)
        column.addLayout(actions)
        for item in exceptions or []:
            self._add_row(item if isinstance(item, dict) else {})

    def _add_row(self, exception: dict | None = None) -> None:
        exception = exception if isinstance(exception, dict) else {}
        row = self.table.rowCount()
        self.table.insertRow(row)
        scope = str(exception.get("scope") or "")
        if scope.startswith("section:"):
            item = QTableWidgetItem(i18n.tr("章节例外"))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            item.setData(Qt.ItemDataRole.UserRole, scope)
            self.table.setItem(row, 0, item)
        else:
            box = QComboBox(self)
            for index in self._card.get("affected_segments") or []:
                box.addItem(i18n.tr("第 {v0} 段", v0=int(index) + 1),
                            f"segment:{index}")
            if scope:
                box.setCurrentIndex(box.findData(scope))
            self.table.setCellWidget(row, 0, box)
        target = QTableWidgetItem(str(exception.get("target") or ""))
        if scope.startswith("section:"):
            target.setFlags(target.flags() & ~Qt.ItemFlag.ItemIsEditable)
        target.setData(Qt.ItemDataRole.UserRole, str(exception.get("note") or ""))
        self.table.setItem(row, 1, target)

    def _remove_row(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            self.table.removeRow(row)

    def exceptions(self) -> list[dict]:
        result = []
        for row in range(self.table.rowCount()):
            box = self.table.cellWidget(row, 0)
            scope_item = self.table.item(row, 0)
            scope = (box.currentData() if box is not None
                     else scope_item.data(Qt.ItemDataRole.UserRole)
                     if scope_item is not None else "")
            target_item = self.table.item(row, 1)
            target = target_item.text().strip() if target_item is not None else ""
            if not scope or not target:
                continue
            note = (target_item.data(Qt.ItemDataRole.UserRole)
                    if target_item is not None else "") or ""
            result.append({"scope": str(scope), "target": target,
                           "note": str(note)})
        return result


class _SplitDialog(QDialog):
    def __init__(self, members: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("拆为不同概念"))
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 16, 20, 16)
        column.setSpacing(10)
        hint = QLabel(i18n.tr("确认这两个原文形式属于不同概念？"), self)
        hint.setWordWrap(True)
        column.addWidget(hint)
        row = QHBoxLayout()
        self.first = QComboBox(self)
        self.second = QComboBox(self)
        self.first.addItems(members)
        self.second.addItems(members)
        if len(members) > 1:
            self.second.setCurrentIndex(1)
        row.addWidget(self.first, 1)
        row.addWidget(self.second, 1)
        column.addLayout(row)
        actions = QHBoxLayout()
        actions.addStretch(1)
        ok = QPushButton(i18n.tr("确认"), self)
        style.set_button(ok, "primary")
        cancel = QPushButton(i18n.tr("取消"), self)
        style.set_button(cancel, "quiet")
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        actions.addWidget(ok)
        actions.addWidget(cancel)
        column.addLayout(actions)

    def forms(self) -> tuple[str, str]:
        return self.first.currentText(), self.second.currentText()


class ConceptDecisionDialog(QDialog):
    saveRequested = Signal(dict, dict)
    previewRequested = Signal(dict)
    applyRequested = Signal(dict, list)
    splitRequested = Signal(dict, str, str)
    refreshRequested = Signal()
    analyzeRequested = Signal(dict)
    detailRequested = Signal(str, int)
    MAX_ROWS = 500

    def __init__(self, view, parent=None, *, job_id: str = "",
                 config=None, on_adjust_cap=None):
        super().__init__(parent)
        self._job_id = str(job_id or "")
        self._config = config
        self._on_adjust_cap = on_adjust_cap
        self.setObjectName("conceptDialog")
        self.setWindowTitle(i18n.tr("译名判断"))
        self.setStyleSheet(_stylesheet())
        self.resize(1080, 760)
        if i18n.is_rtl():
            self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self._loading = False
        self._busy = False
        self._dirty = False
        self._allow_close = False
        self._close_after_save = False
        self._after_save_action = None
        self._snapshot = None
        self._cards = []
        self._details = []
        self._state_revision = None
        self._detail_cache: dict[str, dict] = {}
        self._detail_pending: set[str] = set()
        self._detail_tokens: dict[str, int] = {}
        self._detail_token_seq = 0
        self._detail_errors: dict[str, str] = {}
        self._index = 0
        self._running = False
        self._delivered = False
        self._exceptions = []
        self._mode = "split"
        self._split_note = ""
        self._problem = None
        self._suggestion = None
        self._pre_suggestion = None
        self._analysis_state = "idle"
        self._analysis_error = ""
        self._analysis_usage = (0, 0)
        self._analysis_card_id = ""
        self._analyzing = False
        self._all_rows = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())
        self.stack = QStackedWidget(self)
        root.addWidget(self.stack, 1)
        self._build_empty_page()
        self._build_main_page()
        self._build_examples_page()
        self.set_view(view)

    # ---------------------------------------------------------------- header
    def _build_header(self) -> QFrame:
        header = QFrame(self)
        header.setObjectName("conceptHeader")
        header.setFixedHeight(58)
        row = QHBoxLayout(header)
        row.setContentsMargins(24, 6, 14, 6)
        row.setSpacing(10)
        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(0)
        self.title_label = QLabel(i18n.tr("译名判断"), header)
        self.title_label.setObjectName("conceptTitle")
        self.meta_label = QLabel("", header)
        self.meta_label.setObjectName("conceptMeta")
        titles.addWidget(self.title_label)
        titles.addWidget(self.meta_label)
        row.addLayout(titles)
        row.addStretch(1)
        self.page_label = QLabel("", header)
        self.page_label.setObjectName("conceptPage")
        row.addWidget(self.page_label)
        self.prev_button = style.icon_button("chevron-left", i18n.tr("上一个词"),
                                             size=16, parent=header)
        self.prev_button.setAccessibleName(i18n.tr("上一个词"))
        self.prev_button.clicked.connect(lambda _checked=False: self._navigate(-1))
        self.next_button = style.icon_button("chevron-right", i18n.tr("下一个词"),
                                             size=16, parent=header)
        self.next_button.setAccessibleName(i18n.tr("下一个词"))
        self.next_button.clicked.connect(lambda _checked=False: self._navigate(1))
        row.addWidget(self.prev_button)
        row.addWidget(self.next_button)
        self.more_button = QToolButton(header)
        self.more_button.setObjectName("iconButton")
        self.more_button.setIcon(icons.icon("more", 16, "text-secondary"))
        self.more_button.setIconSize(QSize(16, 16))
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_button.setAccessibleName(i18n.tr("更多操作"))
        self.more_button.setToolTip(i18n.tr("更多操作"))
        menu = QMenu(self.more_button)
        menu.setToolTipsVisible(True)
        self.refresh_action = menu.addAction(
            icons.icon("refresh", 16, "text-secondary"), i18n.tr("刷新"))
        self.refresh_action.triggered.connect(lambda _checked=False: self._refresh_clicked())
        self.exception_action = menu.addAction(
            icons.icon("plus", 16, "text-secondary"), i18n.tr("添加段落例外"))
        self.exception_action.triggered.connect(
            lambda _checked=False: self._exceptions_clicked())
        self.split_action = menu.addAction(
            icons.icon("swap", 16, "text-secondary"), i18n.tr("拆为不同概念"))
        self.split_action.triggered.connect(lambda _checked=False: self._split_clicked())
        self.more_button.setMenu(menu)
        row.addWidget(self.more_button)
        self.close_button = style.icon_button("x", i18n.tr("关闭"), size=16, parent=header)
        self.close_button.setAccessibleName(i18n.tr("关闭"))
        self.close_button.clicked.connect(lambda _checked=False: self.reject())
        row.addWidget(self.close_button)
        return header

    # ------------------------------------------------------------- main page
    def _build_main_page(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        scroll = QScrollArea(page)
        scroll.setObjectName("conceptScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("conceptBody")
        scroll.setWidget(body)
        content = QVBoxLayout(body)
        content.setContentsMargins(24, 12, 24, 18)
        content.setSpacing(8)

        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(12)
        self.mode_switch = style.SegmentedControl(
            [("split", i18n.tr("按语境分译")), ("unify", i18n.tr("统一译名"))], parent=body)
        for key in ("split", "unify"):
            button = self.mode_switch.button(key)
            if button is not None:
                button.setFixedWidth(112)
        self.mode_switch.changed.connect(self._mode_changed)
        mode_row.addWidget(self.mode_switch)
        mode_row.addStretch(1)
        self.analysis_info = QLabel(
            i18n.tr("1 次调用，最多看 {v0} 个例句", v0=12), body)
        self.analysis_info.setObjectName("conceptMeta")
        mode_row.addWidget(self.analysis_info)
        self.analyze_button = QPushButton(i18n.tr("分析用例"), body)
        self.analyze_button.setObjectName("conceptAnalyze")
        style.set_button(self.analyze_button, "secondary")
        style.set_button_icon(self.analyze_button, "sparkles")
        self.analyze_button.clicked.connect(lambda _checked=False: self._analyze_clicked())
        mode_row.addWidget(self.analyze_button)
        content.addLayout(mode_row)

        self._build_banners(content)

        self.editor_stack = QStackedWidget(body)
        self.split_editor = VariantTable(self.editor_stack)
        self.split_editor.changed.connect(self._editor_changed)
        self.unified_editor = UnifiedEditor(self.editor_stack)
        self.unified_editor.changed.connect(self._editor_changed)
        self.editor_stack.addWidget(self.split_editor)
        self.editor_stack.addWidget(self.unified_editor)
        content.addWidget(self.editor_stack)

        self.examples_box = QWidget(body)
        self.examples_box.setObjectName("transparent")
        examples_layout = QVBoxLayout(self.examples_box)
        examples_layout.setContentsMargins(0, 6, 0, 0)
        examples_layout.setSpacing(2)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(12)
        self.examples_title = QLabel(i18n.tr("例句"), self.examples_box)
        self.examples_title.setObjectName("conceptExamplesTitle")
        header.addWidget(self.examples_title)
        self.main_counts = _CountBar(interactive=False, parent=self.examples_box)
        header.addWidget(self.main_counts)
        header.addStretch(1)
        examples_layout.addLayout(header)
        self.preview_rows = QWidget(self.examples_box)
        self.preview_rows.setObjectName("transparent")
        self.preview_rows_layout = QVBoxLayout(self.preview_rows)
        self.preview_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.preview_rows_layout.setSpacing(0)
        examples_layout.addWidget(self.preview_rows)
        content.addWidget(self.examples_box)

        self.status = QLabel("", body)
        self.status.setObjectName("conceptStatusLine")
        self.status.setWordWrap(True)
        self.status.setVisible(False)
        content.addWidget(self.status)
        content.addStretch(1)
        layout.addWidget(scroll, 1)

        footer = QFrame(page)
        footer.setObjectName("conceptFooter")
        footer.setFixedHeight(58)
        footer_row = QHBoxLayout(footer)
        footer_row.setContentsMargins(24, 0, 24, 0)
        footer_row.setSpacing(8)
        self.preview = QPushButton(i18n.tr("查看全部用例"), footer)
        style.set_button(self.preview, "secondary")
        style.set_button_icon(self.preview, "book")
        self.preview.clicked.connect(lambda _checked=False: self._preview_clicked())
        footer_row.addWidget(self.preview)
        footer_row.addStretch(1)
        self.footer_hint = QLabel("", footer)
        self.footer_hint.setObjectName("conceptFooterHint")
        footer_row.addWidget(self.footer_hint)
        self.cancel_button = QPushButton(i18n.tr("取消"), footer)
        style.set_button(self.cancel_button, "quiet")
        self.cancel_button.clicked.connect(lambda _checked=False: self.reject())
        footer_row.addWidget(self.cancel_button)
        self.save = QPushButton(i18n.tr("保存分译"), footer)
        style.set_button(self.save, "primary")
        self.save.clicked.connect(lambda _checked=False: self._save_clicked())
        footer_row.addWidget(self.save)
        layout.addWidget(footer)
        self.main_page = page
        self.stack.addWidget(page)

    def _build_banners(self, content: QVBoxLayout) -> None:
        self.suggestion_banner = _Banner("accent", "sparkles", self)
        self.revert_button = self.suggestion_banner.add_button(
            i18n.tr("撤掉建议"), self._revert_suggestion)
        content.addWidget(self.suggestion_banner)
        self.busy_banner = _Banner("accent", "clock", self)
        content.addWidget(self.busy_banner)
        self.error_banner = _Banner("warning", "alert", self)
        self.retry_button = self.error_banner.add_button(
            i18n.tr("再试一次"), self._retry_analysis, kind="secondary")
        content.addWidget(self.error_banner)
        self.cap_banner = _Banner("warning", "alert", self)
        self.adjust_button = self.cap_banner.add_button(
            i18n.tr("调整上限"), self._adjust_cap, kind="secondary")
        content.addWidget(self.cap_banner)
        self.validation_banner = _Banner("danger", "alert", self)
        content.addWidget(self.validation_banner)
        self.running_banner = _Banner("warning", "info", self)
        content.addWidget(self.running_banner)
        self.delivered_banner = _Banner("muted", "info", self)
        content.addWidget(self.delivered_banner)

    # --------------------------------------------------------- examples page
    def _build_examples_page(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        scroll = QScrollArea(page)
        scroll.setObjectName("conceptScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("conceptBody")
        scroll.setWidget(body)
        content = QVBoxLayout(body)
        content.setContentsMargins(24, 12, 24, 18)
        content.setSpacing(4)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(14)
        title = QLabel(i18n.tr("全部用例"), body)
        title.setObjectName("conceptExamplesTitle")
        header.addWidget(title)
        self.all_counts = _CountBar(interactive=True, parent=body)
        self.all_counts.changed.connect(self._filter_examples)
        header.addWidget(self.all_counts)
        header.addStretch(1)
        self.back_button = QPushButton(i18n.tr("返回分译"), body)
        style.set_button(self.back_button, "quiet")
        self.back_button.clicked.connect(lambda _checked=False: self._back_to_main())
        header.addWidget(self.back_button)
        content.addLayout(header)
        self.all_rows = QWidget(body)
        self.all_rows.setObjectName("transparent")
        self.all_rows_layout = QVBoxLayout(self.all_rows)
        self.all_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.all_rows_layout.setSpacing(0)
        content.addWidget(self.all_rows)
        content.addStretch(1)
        layout.addWidget(scroll, 1)

        footer = QFrame(page)
        footer.setObjectName("conceptFooter")
        footer.setFixedHeight(58)
        footer_row = QHBoxLayout(footer)
        footer_row.setContentsMargins(24, 0, 24, 0)
        footer_row.setSpacing(8)
        self.examples_hint = QLabel(
            i18n.tr("条件不明的段落要逐段看，不能一起改。改完可以撤销。"), footer)
        self.examples_hint.setObjectName("conceptFooterHint")
        self.examples_hint.setWordWrap(True)
        footer_row.addWidget(self.examples_hint, 1)
        self.apply = QPushButton(i18n.tr("改勾选的 {v0} 段", v0=0), footer)
        style.set_button(self.apply, "primary")
        self.apply.clicked.connect(lambda _checked=False: self._apply_clicked())
        footer_row.addWidget(self.apply)
        layout.addWidget(footer)
        self.examples_page = page
        self.stack.addWidget(page)

    def _build_empty_page(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 26, 24, 46)
        layout.setSpacing(6)
        layout.addStretch(1)
        icon = icons.IconLabel("check-circle", 30, "text-muted", parent=page)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
        title = QLabel(i18n.tr("没有需要判断的词"), page)
        title.setObjectName("conceptEmptyTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        hint = QLabel(
            i18n.tr("同一个词出现两种以上译法时，会列在这里。"), page)
        hint.setObjectName("conceptEmptyHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(hint)
        layout.addStretch(1)
        self.empty_page = page
        self.stack.addWidget(page)

    # ------------------------------------------------------------- view data
    def card(self) -> dict:
        return self._cards[self._index] if 0 <= self._index < len(self._cards) else {}

    def detail(self) -> dict:
        if 0 <= self._index < len(self._details):
            value = self._details[self._index]
            if isinstance(value, dict):
                return value
        return {}

    def _card_id(self) -> str:
        return str(self.card().get("card_id") or "")

    def _card_for_id(self, card_id: str) -> dict:
        wanted = str(card_id or "")
        return next((card for card in self._cards
                     if str(card.get("card_id") or "") == wanted), {})

    @staticmethod
    def _kind_from_card(card: dict) -> str:
        decision = card.get("decision") or {}
        contextual = bool(decision.get("contextual_variants"))
        preferred = str(decision.get("preferred_target") or "").strip()
        unified = bool(preferred) and not decision.get("keep_variants") and not contextual
        return ("contextual" if contextual else "unified" if unified
                else "keep" if decision.get("keep_variants") else "none")

    @staticmethod
    def _fallback_summary(card: dict) -> dict:
        options = card.get("options") or []
        indexes = {
            index for option in options if isinstance(option, dict)
            for index in option.get("segment_indexes") or []
            if isinstance(index, int) and not isinstance(index, bool)
        }
        affected = card.get("affected_segments") or []
        if not indexes and isinstance(affected, list):
            indexes = {index for index in affected
                       if isinstance(index, int) and not isinstance(index, bool)}
        return {
            "segment_count": len(indexes),
            "variant_count": len(options),
            "counts": {"conforms": 0, "conflicts": 0, "unclear": 0},
        }

    @staticmethod
    def _fallback_detail(card: dict) -> dict:
        decision = card.get("decision") or {}
        contextual = bool(decision.get("contextual_variants"))
        preferred = str(decision.get("preferred_target") or "").strip()
        unified = bool(preferred) and not decision.get("keep_variants") and not contextual
        options = card.get("options") or []
        rows = []
        for option in options:
            for item in (option.get("evidence") or [])[:2]:
                if isinstance(item, dict):
                    rows.append({
                        "segment_index": int(item.get("segment_index") or 0),
                        "source": item.get("source") or "",
                        "target": item.get("target") or "",
                        "status": "", "status_label": "", "reason_code": "",
                        "variant": "", "matched_targets": [], "unregistered": False,
                        "cues": [], "blocked_reason": "", "selectable": False,
                        "protected": [],
                    })
        return {
            "card_id": str(card.get("card_id") or ""),
            "kind": ("contextual" if contextual else "unified" if unified
                     else "keep" if decision.get("keep_variants") else "none"),
            "contextual": contextual, "unified": unified,
            "examples": rows,
            "summary": {
                "segment_count": len(rows),
                "variant_count": len(options),
                "counts": {"conforms": 0, "conflicts": 0, "unclear": 0},
            },
            "analysis_examples": len(rows),
        }

    def set_view(self, view) -> None:
        view = view if isinstance(view, dict) else {}
        if "view" in view and isinstance(view.get("view"), dict):
            view = view["view"]
        wanted = self.card().get("card_id")
        cards = list(view.get("cards") or [])
        self._cards = cards
        self._state_revision = view.get("state_revision")
        details = view.get("details")
        new_ids = [str(card.get("card_id") or "") for card in cards]
        cache = {card_id: detail for card_id, detail in self._detail_cache.items()
                 if card_id in new_ids and isinstance(detail, dict)}
        if isinstance(details, list) and len(details) == len(cards):
            merged = []
            for index, card in enumerate(cards):
                card_id = new_ids[index]
                detail = details[index]
                if isinstance(detail, dict):
                    cache[card_id] = detail
                    merged.append(detail)
                elif card_id in cache:
                    merged.append(cache[card_id])
                else:
                    merged.append(None)
            self._details = merged
        else:
            self._details = [self._fallback_detail(card) for card in cards]
            cache = {str(card.get("card_id") or ""): detail
                     for card, detail in zip(cards, self._details)}
        self._detail_cache = cache
        self._detail_pending.clear()
        self._detail_tokens.clear()
        self._detail_errors.clear()
        self._running = bool(view.get("running", False))
        self._delivered = bool(view.get("delivered", False))
        self._snapshot = None
        self._suggestion = None
        self._pre_suggestion = None
        self._analysis_state = "idle"
        self._analysis_error = ""
        self._analysis_usage = (0, 0)
        self._analyzing = False
        self._all_rows = []
        if not self._cards:
            self._index = 0
            self.title_label.setText(i18n.tr("译名判断"))
            self.meta_label.setVisible(False)
            self.page_label.setVisible(False)
            for widget in (self.prev_button, self.next_button, self.more_button):
                widget.setVisible(False)
            self.stack.setCurrentWidget(self.empty_page)
            self.resize(1080, 280)
            self._sync()
            return
        for widget in (self.prev_button, self.next_button, self.more_button):
            widget.setVisible(True)
        self.meta_label.setVisible(True)
        self.page_label.setVisible(True)
        self._index = next((i for i, card in enumerate(self._cards)
                            if card.get("card_id") == wanted), 0)
        self.stack.setCurrentWidget(self.main_page)
        self._load_card()

    def _load_card(self) -> None:
        self._loading = True
        try:
            card = self.card()
            detail = self.detail()
            decision = card.get("decision") or {}
            kind = str(detail.get("kind") or self._kind_from_card(card))
            self._mode = "unify" if kind == "unified" else "split"
            self.mode_switch.set_value(self._mode)
            self.editor_stack.setCurrentIndex(0 if self._mode == "split" else 1)
            self.split_editor.set_card(card, decision)
            self.unified_editor.set_card(card, decision)
            self._split_note = str(decision.get("note") or "")
            self._exceptions = [dict(item) for item in (decision.get("exceptions") or [])
                                if isinstance(item, dict)]
            self._dirty = False
            self._snapshot = None
            self._suggestion = None
            self._pre_suggestion = None
            self._analysis_state = "idle"
            self._analysis_error = ""
            self._analysis_usage = (0, 0)
            self._analyzing = False
            self._problem = None
            self.status.setText("")
            self.status.setVisible(False)
            self._update_header()
            self._update_main_examples()
            self._update_example_counts()
            self.stack.setCurrentWidget(self.main_page)
        finally:
            self._loading = False
        self._sync()
        card_id = self._card_id()
        if card_id and not self.detail():
            QTimer.singleShot(0, lambda value=card_id: self._ensure_detail(value))

    def _ensure_detail(self, card_id: str) -> None:
        if not Shiboken.isValid(self):
            return
        card_id = str(card_id or "")
        if card_id != self._card_id():
            return
        if not card_id or card_id not in {
                str(card.get("card_id") or "") for card in self._cards}:
            return
        index = next((i for i, card in enumerate(self._cards)
                      if str(card.get("card_id") or "") == card_id), None)
        if index is None or isinstance(self._details[index], dict):
            return
        if card_id in self._detail_pending:
            return
        self._detail_token_seq += 1
        token = self._detail_token_seq
        self._detail_pending.add(card_id)
        self._detail_tokens[card_id] = token
        self.detailRequested.emit(card_id, token)

    def receive_card_detail(self, result, card_id: str | None = None,
                            token: int | None = None) -> None:
        if not Shiboken.isValid(self):
            return
        if card_id is None and isinstance(result, dict):
            card_id = result.get("card_id")
        card_id = str(card_id or "")
        if token is None:
            if card_id != self._card_id() or card_id not in self._detail_tokens:
                return
            token = self._detail_tokens.get(card_id)
        if self._detail_tokens.get(card_id) != token:
            return
        self._detail_pending.discard(card_id)
        self._detail_tokens.pop(card_id, None)
        if not isinstance(result, dict) or result.get("error"):
            error = (str(result.get("error") or "")
                     if isinstance(result, dict) else "")
            self._detail_errors[card_id] = error
            if self._card_id() == card_id:
                self._update_main_examples()
                if error:
                    self.show_error(error)
            return
        if str(result.get("card_id") or card_id) != card_id:
            return
        if self._card_id() != card_id:
            return
        index = next((i for i, card in enumerate(self._cards)
                      if str(card.get("card_id") or "") == card_id), None)
        if index is None:
            return
        self._detail_errors.pop(card_id, None)
        self._detail_cache[card_id] = result
        self._details[index] = result
        self._update_header()
        self._update_main_examples()
        self._update_example_counts()
        self._sync()

    def _update_header(self) -> None:
        card = self.card()
        if not card:
            return
        members = [str(item) for item in card.get("members") or [] if str(item)]
        self.title_label.setText(members[0] if len(members) == 1 else " / ".join(members))
        detail = self.detail()
        summary = (detail.get("summary") if detail
                   else self._fallback_summary(card)) or {}
        total = int(summary.get("segment_count") or 0)
        variants = int(summary.get("variant_count") or 0)
        if self.stack.currentWidget() is self.examples_page:
            self.meta_label.setText(
                i18n.tr("统一译名已保存") if self._mode == "unify"
                else i18n.tr("分译已保存"))
        else:
            self.meta_label.setText(
                i18n.tr("{v0} 段里有 {v1} 种译法", v0=total, v1=variants))
        self.page_label.setText(
            i18n.tr("第 {v0} 个，共 {v1} 个", v0=self._index + 1,
                    v1=len(self._cards)))

    # ------------------------------------------------------------- examples
    def _example_html(self, row: dict) -> tuple[str, str, str, str, str]:
        card = self.card()
        members = card.get("members") or []
        source_html = _source_html(row.get("source") or "", members, row.get("cues") or [])
        status = str(row.get("status") or "")
        expected = str(row.get("variant") or "")
        replaceable = bool(
            status == "conflicts" and not row.get("unregistered")
            and not row.get("blocked_reason"))
        matched = (row.get("matched_targets") or []) if replaceable else []
        target_html = _target_html(row.get("target") or "", matched,
                                   expected if replaceable else "")
        label = i18n.tr(str(row.get("status_label") or "")) if status else ""
        tone = {"conforms": "ok", "conflicts": "bad", "unclear": "warn"}.get(status, "")
        reason = self._row_reason(row)
        return source_html, target_html, label, reason, tone

    def _row_reason(self, row: dict) -> str:
        status = str(row.get("status") or "")
        if not status or status == "conforms":
            if row.get("blocked_reason") in ("human", "locked") and status == "conflicts":
                return i18n.tr("这段你改过，不会动它") if row.get("blocked_reason") == "human" \
                    else i18n.tr("这段已锁定，不会动它")
            return ""
        if row.get("blocked_reason") == "human":
            return i18n.tr("这段你改过，不会动它")
        if row.get("blocked_reason") == "locked":
            return i18n.tr("这段已锁定，不会动它")
        code = str(row.get("reason_code") or "")
        if code == "unregistered":
            return i18n.tr("没用这几个译名，可能省略了")
        if code == "no_cues":
            return i18n.tr("没有出现任何线索")
        if code == "multiple_cues":
            return i18n.tr("两个译名的线索都出现了")
        if code == "empty_target":
            return i18n.tr("这一段还没有译文")
        if code == "other_target":
            expected = str(row.get("variant") or "")
            cues = "、".join(str(item) for item in (row.get("cues") or []) if str(item))
            if cues:
                return i18n.tr("有 {v0}，该用「{v1}」", v0=cues, v1=expected)
            matched = "、".join(str(item) for item in (row.get("matched_targets") or [])
                               if str(item))
            if matched:
                return i18n.tr("用了「{v0}」，该用「{v1}」", v0=matched, v1=expected)
            return i18n.tr("该用「{v0}」", v0=expected)
        return ""

    def _make_example_row(self, row: dict, *, selectable_row: bool,
                          first: bool, all_view: bool) -> QFrame:
        frame = QFrame(self)
        frame.setObjectName("conceptExampleRow")
        frame.setProperty("first", "true" if first else "false")
        logical = QHBoxLayout(frame)
        logical.setContentsMargins(0, 8, 0, 8)
        logical.setSpacing(14 if all_view else 16)
        if all_view:
            mark = QWidget(frame)
            mark.setObjectName("transparent")
            mark.setFixedWidth(18)
            mark_layout = QVBoxLayout(mark)
            mark_layout.setContentsMargins(0, 2, 0, 0)
            mark_layout.setSpacing(0)
            checkbox = None
            if selectable_row:
                checkbox = style.CheckBox("", mark)
                checkbox.setProperty("iconOnly", "true")
                checkbox.setAccessibleName(
                    i18n.tr("选择第 {v0} 段", v0=int(row.get("segment_index") or 0) + 1))
                checkbox.setChecked(True)
                checkbox.stateChanged.connect(
                    lambda _state=0: self._selection_changed())
                mark_layout.addWidget(checkbox)
            elif row.get("blocked_reason") in ("human", "locked"):
                lock = icons.IconLabel("lock", 14, "text-muted", parent=mark)
                lock.setAccessibleName(
                    i18n.tr("这段你改过，不会动它")
                    if row.get("blocked_reason") == "human"
                    else i18n.tr("这段已锁定，不会动它"))
                mark_layout.addWidget(lock)
            logical.addWidget(mark)
        number = QLabel(str(int(row.get("segment_index") or 0) + 1), frame)
        number.setObjectName("conceptExampleNumber")
        number.setFixedWidth(34)
        number.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        logical.addWidget(number)
        source_html, target_html, label, reason, tone = self._example_html(row)
        source = QLabel(source_html, frame)
        source.setObjectName("conceptExampleSource")
        source.setTextFormat(Qt.TextFormat.RichText)
        source.setWordWrap(True)
        source.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        source.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        source.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        logical.addWidget(source, 1)
        target = QLabel(target_html, frame)
        target.setObjectName("conceptExampleTarget")
        target.setTextFormat(Qt.TextFormat.RichText)
        target.setWordWrap(True)
        target.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        target.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        target.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        logical.addWidget(target, 1)
        status_box = QWidget(frame)
        status_box.setObjectName("transparent")
        status_box.setFixedWidth(160 if all_view else 176)
        status_layout = QVBoxLayout(status_box)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(1)
        status_label = QLabel(label, status_box)
        status_label.setObjectName("conceptStatus")
        status_label.setProperty("state", tone or "warn")
        status_layout.addWidget(status_label)
        reason_label = QLabel(reason, status_box)
        reason_label.setObjectName("conceptReason")
        reason_label.setWordWrap(True)
        reason_label.setVisible(bool(reason))
        status_layout.addWidget(reason_label)
        status_layout.addStretch(1)
        logical.addWidget(status_box)
        return frame

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _update_main_examples(self) -> None:
        self._clear_layout(self.preview_rows_layout)
        detail = self.detail()
        if not detail:
            self.examples_box.setVisible(True)
            self.main_counts.setVisible(False)
            loading = QLabel(self._detail_errors.get(
                self._card_id(), i18n.tr("正在读取…")), self.preview_rows)
            loading.setObjectName("conceptLoadingHint")
            loading.setWordWrap(True)
            self.preview_rows_layout.addWidget(loading)
            return
        rows = list(detail.get("examples") or [])
        if not rows:
            self.examples_box.setVisible(False)
            return
        self.examples_box.setVisible(True)
        decided = str(detail.get("kind") or "") in ("contextual", "unified")
        self.main_counts.setVisible(decided)
        shown = rows[:MAX_PREVIEW_ROWS]
        for position, row in enumerate(shown):
            if not isinstance(row, dict):
                continue
            widget = self._make_example_row(row, selectable_row=False,
                                            first=position == 0, all_view=False)
            self.preview_rows_layout.addWidget(widget)

    def _update_example_counts(self, current_key: str = "all") -> None:
        detail = self.detail()
        if not detail:
            self.main_counts.setVisible(False)
            return
        summary = detail.get("summary") or {}
        counts = summary.get("counts") or {}
        total = int((counts.get("conforms") or 0) + (counts.get("conflicts") or 0)
                    + (counts.get("unclear") or 0))
        self.main_counts.set_counts(counts, total)
        self.all_counts.set_counts(counts, total, current_key=current_key)

    def _build_all_examples(self) -> None:
        self._clear_layout(self.all_rows_layout)
        self._all_rows = []
        detail = self.detail()
        rows = [row for row in detail.get("examples") or [] if isinstance(row, dict)]
        if not rows:
            empty = QLabel(i18n.tr("没有符合条件的用例"), self.all_rows)
            empty.setObjectName("conceptEmptyHint")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.all_rows_layout.addWidget(empty)
            return
        for position, row in enumerate(rows):
            frame = self._make_example_row(row, selectable_row=bool(row.get("selectable")),
                                           first=position == 0, all_view=True)
            self.all_rows_layout.addWidget(frame)
            checkbox = None
            for child in frame.findChildren(style.CheckBox):
                checkbox = child
                break
            self._all_rows.append({"frame": frame, "checkbox": checkbox,
                                   "status": str(row.get("status") or ""),
                                   "index": int(row.get("segment_index") or 0),
                                   "selectable": bool(row.get("selectable"))})
        self._filter_examples(self._current_filter_key())

    def _current_filter_key(self) -> str:
        for key in ("all", "conforms", "conflicts", "unclear"):
            widget = self.all_counts._keys.get(key)
            if isinstance(widget, QPushButton) and widget.isChecked():
                return key
        return "all"

    def _filter_examples(self, key: str) -> None:
        key = str(key or "all")
        for entry in self._all_rows:
            frame = entry["frame"]
            frame.setVisible(key == "all" or entry["status"] == key)
        self._selection_changed()

    def _selection_changed(self, *_args) -> None:
        self._sync()

    def selected(self) -> list[int]:
        selected = []
        for entry in self._all_rows:
            checkbox = entry.get("checkbox")
            if checkbox is not None and checkbox.isChecked() and entry.get("selectable"):
                selected.append(int(entry.get("index")))
        return sorted(selected)

    # --------------------------------------------------------------- notices
    def _validation_problem(self) -> dict | None:
        if not self.card():
            return None
        if self._mode == "split":
            return self.split_editor.validation_problem()
        return self.unified_editor.validation_problem()

    def _usage_text(self) -> str:
        calls, tokens = self._analysis_usage
        if not calls:
            return ""
        return i18n.tr("用了 {v0} 次调用 · {v1} token", v0=int(calls),
                       v1=f"{int(tokens):,}")

    def _sync_notices(self) -> None:
        has_card = bool(self.card())
        detail = self.detail()
        suggestion = self._suggestion
        show_suggestion = bool(
            has_card and suggestion
            and suggestion.get("recommendation") == self._mode)
        self.suggestion_banner.setVisible(show_suggestion)
        if show_suggestion:
            reason = _escape(suggestion.get("reason") or "")
            if suggestion.get("recommendation") == "unify":
                title = i18n.tr("建议统一为「{v0}」，还没保存。",
                                v0=suggestion.get("preferred_target") or "")
            else:
                title = i18n.tr("建议分译，还没保存。")
            text = f"<b>{_escape(title)}</b>"
            if reason:
                text += " " + reason
            self.suggestion_banner.set_html(text)
            self.suggestion_banner.set_meta(self._usage_text())

        self.busy_banner.setVisible(bool(has_card and self._analyzing))
        if self._analyzing:
            count = int(detail.get("analysis_examples") or 0)
            if not count:
                count = 12
            self.busy_banner.set_html(
                "<b>" + _escape(i18n.tr("正在看 {v0} 个例句，可以先接着填",
                                        v0=count)) + "</b>")

        failed = has_card and self._analysis_state == "failed"
        self.error_banner.setVisible(failed)
        if failed:
            message = str(self._analysis_error or "")
            text = "<b>" + _escape(i18n.tr("分析没成功")) + "</b>"
            if message:
                text += " " + _escape(message) + "，" + _escape(
                    i18n.tr("已填的内容没动。"))
            self.error_banner.set_html(text)
            self.error_banner.set_meta(self._usage_text())

        capped = has_card and self._analysis_state == "cap"
        self.cap_banner.setVisible(capped)
        if capped:
            text = ("<b>" + _escape(i18n.tr("这个任务的调用次数已到上限。"))
                    + "</b> " + _escape(i18n.tr("你仍可以自己填写并保存")))
            if self._analysis_error and "上限记录已损坏" in self._analysis_error:
                text += " " + _escape(self._analysis_error)
            self.cap_banner.set_html(text)
            self.cap_banner.set_meta(self._usage_text())

        problem = self._problem
        code = str((problem or {}).get("code") or "")
        validation_visible = bool(
            has_card and code in ("duplicate_cue", "cue_equals_form",
                                  "too_many_targets", "too_many_cues",
                                  "cue_too_long", "preferred_too_long"))
        self.validation_banner.setVisible(validation_visible)
        if validation_visible:
            if code == "duplicate_cue":
                text = ("<b>" + _escape(i18n.tr("线索重复")) + "</b> "
                        + _escape(i18n.tr(
                            "「{v0}」同时写在「{v1}」和「{v2}」里，两边分不开。删掉其中一个再保存",
                            v0=problem.get("cue") or "",
                            v1=problem.get("first") or "",
                            v2=problem.get("second") or "")))
            elif code == "cue_equals_form":
                text = _escape(i18n.tr("语境线索不能等于概念词形。"))
            else:
                text = _escape(i18n.tr("保存前请先修正表格里的问题。"))
            self.validation_banner.set_html(text)

        self.running_banner.setVisible(bool(has_card and self._running))
        if has_card and self._running:
            self.running_banner.set_html(
                "<b>" + _escape(i18n.tr("任务正在翻译")) + "</b> "
                + _escape(i18n.tr("翻译进行时不能保存。填的内容会留着，等译完或暂停后再点保存。")))
        self.delivered_banner.setVisible(bool(has_card and self._delivered))
        if has_card and self._delivered:
            self.delivered_banner.set_html(
                "<b>" + _escape(i18n.tr("已经交付过")) + "</b> "
                + _escape(i18n.tr("保存后，这本书要重新生成交付文件。")))

    def _sync(self, *_args) -> None:
        has_card = bool(self.card())
        self._problem = self._validation_problem() if has_card else None
        self._sync_notices()
        editable = bool(has_card and not self._busy)
        self.mode_switch.setEnabled(editable)
        self.split_editor.setEnabled(editable)
        self.unified_editor.setEnabled(editable)
        self.analyze_button.setEnabled(bool(editable and not self._analyzing))
        self.save.setEnabled(bool(editable and self._dirty and self._problem is None
                                  and not self._running))
        self.save.setText(i18n.tr("保存统一译名") if self._mode == "unify"
                          else i18n.tr("保存分译"))
        detail_kind = str(self.detail().get("kind")
                          or self._kind_from_card(self.card()))
        self.preview.setEnabled(bool(editable and not self._dirty
                                     and detail_kind in ("contextual", "unified")))
        self.cancel_button.setEnabled(not self._busy)
        self.close_button.setEnabled(not self._busy)
        self.more_button.setEnabled(not self._busy)
        self.prev_button.setEnabled(bool(editable and self._index > 0))
        self.next_button.setEnabled(bool(editable and self._index < len(self._cards) - 1))
        self.refresh_action.setEnabled(not self._busy)
        self.exception_action.setEnabled(editable)
        self.split_action.setEnabled(bool(editable and len(self.card().get("members") or []) > 1))
        hint = ""
        if has_card and self._mode == "split" and self._problem:
            code = str(self._problem.get("code") or "")
            if code in ("need_two_targets", "empty_target"):
                hint = i18n.tr("至少填两个不同的译名")
            elif code == "empty_cues":
                hint = i18n.tr("每个译名至少要有一条线索")
        elif has_card and self._mode == "unify" and self._problem:
            if self._problem.get("code") == "empty_preferred":
                hint = i18n.tr("请填写统一译名")
        self.footer_hint.setText(hint)
        self.footer_hint.setVisible(bool(hint))
        selected = self.selected()
        snapshot_ok = bool(self._snapshot and self._snapshot_card_id() == self.card().get("card_id"))
        self.apply.setEnabled(bool(editable and not self._dirty and snapshot_ok
                                   and selected and not self._running))
        self.apply.setText(i18n.tr("改勾选的 {v0} 段", v0=len(selected)))
        self.back_button.setEnabled(not self._busy)
        for widget in self.all_counts.findChildren(QPushButton):
            widget.setEnabled(not self._busy)

    def _snapshot_card_id(self) -> str:
        if not isinstance(self._snapshot, dict):
            return ""
        return str((self._snapshot.get("card") or {}).get("card_id") or "")

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        self._focus_initial()
        QTimer.singleShot(0, self._focus_initial)

    def _focus_initial(self) -> None:
        if not Shiboken.isValid(self):
            return
        if not self.isVisible():
            return
        if self.card() and self.stack.currentWidget() is self.main_page:
            if self._mode == "split" and self.split_editor.rows:
                target = self.split_editor.rows[0].target
            else:
                target = self.analyze_button
        else:
            target = self.close_button
        if target is not None and target.isVisible() and target.isEnabled():
            target.setFocus(Qt.FocusReason.OtherFocusReason)

    # --------------------------------------------------------------- actions
    def _editor_changed(self) -> None:
        if self._loading:
            return
        self._dirty = True
        self._snapshot = None
        self.status.setVisible(False)
        self._sync()

    def _mode_changed(self, value: str) -> None:
        if self._loading:
            return
        value = "unify" if value == "unify" else "split"
        if value == self._mode:
            return
        self._mode = value
        self.editor_stack.setCurrentIndex(0 if value == "split" else 1)
        self._dirty = True
        self._snapshot = None
        self.status.setVisible(False)
        self._sync()

    def fields(self) -> dict:
        exceptions = [dict(item) for item in self._exceptions]
        if self._mode == "split":
            return {
                "keep_variants": True,
                "preferred_target": "",
                "contextual_variants": self.split_editor.fields(),
                "rejected_alternatives": self.split_editor.rejected.items(),
                "note": self._split_note,
                "exceptions": exceptions,
            }
        return {
            "preferred_target": self.unified_editor.preferred_target(),
            "keep_variants": False,
            "contextual_variants": [],
            "rejected_alternatives": [],
            "note": self.unified_editor.note_text(),
            "exceptions": exceptions,
        }

    def _save_clicked(self) -> None:
        if self._busy or not self.card() or not self.save.isEnabled():
            return
        self.saveRequested.emit(self.card(), self.fields())

    def _save_finished(self, result) -> None:
        was_close = self._close_after_save
        action = self._after_save_action
        self._close_after_save = False
        self._after_save_action = None
        self.set_view(result)
        self.status.setVisible(False)
        if action is not None:
            action()
        if was_close:
            self._allow_close = True
            super().reject()

    def save_failed(self, error: str) -> None:
        self._close_after_save = False
        self._after_save_action = None
        self.show_error(error)

    def _apply_finished(self, result) -> None:
        result = result if isinstance(result, dict) else {}
        changed = int(result.get("changed") or 0)
        view = result.get("view") if isinstance(result.get("view"), dict) else {}
        self.set_view(view)
        self.stack.setCurrentWidget(self.main_page)
        self._update_header()
        self.status.setText(i18n.tr("已修改 {v0} 段；这些段需要重新审校。", v0=changed))
        self.status.setVisible(True)
        self._sync()

    def show_error(self, error: str) -> None:
        message = str(error or "")
        if "仍在执行" in message or "任务正在" in message:
            self._running = True
        self.status.setText(message)
        self.status.setVisible(bool(message))
        self._sync()

    def _preview_clicked(self) -> None:
        if self._busy or not self.card() or not self.preview.isEnabled():
            return
        self.previewRequested.emit(self.card())

    def _apply_clicked(self) -> None:
        if self._busy or not self._snapshot or not self.apply.isEnabled():
            return
        self.applyRequested.emit(self._snapshot, self.selected())

    def set_preview(self, snapshot) -> None:
        if not isinstance(snapshot, dict):
            return
        self._snapshot = snapshot
        self._build_all_examples()
        self.stack.setCurrentWidget(self.examples_page)
        self._update_header()
        self._sync()

    def _back_to_main(self) -> None:
        if self._busy:
            return
        self.stack.setCurrentWidget(self.main_page)
        self._update_header()
        self._sync()

    # -------------------------------------------------------------- analysis
    def _analyze_clicked(self) -> None:
        if self._busy or self._analyzing or not self.card():
            return
        had_focus = self.analyze_button.hasFocus()
        self._analyzing = True
        self._analysis_state = "busy"
        self._analysis_error = ""
        self._analysis_usage = (0, 0)
        self._analysis_card_id = str(self.card().get("card_id") or "")
        self.status.setVisible(False)
        if had_focus:
            if (self._mode == "split" and self.split_editor.rows
                    and self.split_editor.rows[0].target.isVisibleTo(self)):
                self.split_editor.rows[0].target.setFocus(Qt.FocusReason.OtherFocusReason)
            else:
                self.mode_switch.setFocus(Qt.FocusReason.OtherFocusReason)
        self._sync()
        self.analyzeRequested.emit(self.card())

    def _focus_for_analysis(self, has_suggestion: bool) -> None:
        QTimer.singleShot(
            0, lambda value=has_suggestion: self._apply_analysis_focus(value))

    def _apply_analysis_focus(self, has_suggestion: bool) -> None:
        if not Shiboken.isValid(self) or not self.isVisible():
            return
        target = None
        if (has_suggestion and self._mode == "split"
                and self.split_editor.rows):
            target = self.split_editor.rows[0].target
        if target is None or not target.isVisibleTo(self) or not target.isEnabled():
            target = self.analyze_button
        if target is not None and target.isVisibleTo(self) and target.isEnabled():
            target.setFocus(Qt.FocusReason.OtherFocusReason)

    def _capture_pre_suggestion(self) -> dict:
        return {
            "mode": self._mode,
            "split_variants": self.split_editor.fields(),
            "split_rejected": self.split_editor.rejected.items(),
            "split_note": self._split_note,
            "unified_preferred": self.unified_editor.preferred_target(),
            "unified_note": self.unified_editor.note_text(),
            "dirty": self._dirty,
        }

    def apply_analysis_result(self, result: dict, card_id: str | None = None) -> None:
        result = result if isinstance(result, dict) else {}
        current_card_id = str(self.card().get("card_id") or "")
        if card_id is not None and str(card_id) != current_card_id:
            return
        if self._analysis_state == "busy" and self._analysis_card_id not in ("", current_card_id):
            return
        self._analyzing = False
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        calls = int(result.get("calls") or usage.get("calls") or 0)
        tokens = int(usage.get("total_tokens") or usage.get("tokens") or 0)
        self._analysis_usage = (calls, tokens)
        if not result.get("ok"):
            error = str(result.get("error") or "")
            self._analysis_state = ("cap" if ("上限" in error or "cap" in error.casefold())
                                    else "failed")
            self._analysis_error = error
            self._sync()
            self._focus_for_analysis(False)
            return
        self._pre_suggestion = self._capture_pre_suggestion()
        recommendation = str(result.get("recommendation") or "split")
        preferred = str(result.get("preferred_target") or "").strip()
        reason = str(result.get("reason") or "").strip()
        if recommendation == "unify":
            if not preferred:
                for variant in result.get("variants") or []:
                    if isinstance(variant, dict) and str(variant.get("target") or "").strip():
                        preferred = str(variant.get("target")).strip()
                        break
            self._set_mode("unify")
            self.unified_editor.set_suggestion({**result, "preferred_target": preferred})
            self._suggestion = {"recommendation": "unify",
                                "preferred_target": preferred, "reason": reason}
        else:
            variants = [dict(item) for item in result.get("variants") or []
                        if isinstance(item, dict)]
            rejected = [dict(item) for item in result.get("rejected_alternatives") or []
                        if isinstance(item, dict)]
            self._set_mode("split")
            self.split_editor.set_card_context(self.card())
            self.split_editor.set_suggestion(variants, rejected, emit=False)
            if reason:
                self._split_note = reason
            self._suggestion = {"recommendation": "split", "reason": reason}
        self._analysis_state = "idle"
        self._analysis_error = ""
        self._dirty = True
        self._snapshot = None
        self._sync()
        self._focus_for_analysis(True)

    def _set_mode(self, mode: str) -> None:
        self._mode = "unify" if mode == "unify" else "split"
        self._loading = True
        try:
            self.mode_switch.set_value(self._mode)
            self.editor_stack.setCurrentIndex(0 if self._mode == "split" else 1)
        finally:
            self._loading = False

    def _revert_suggestion(self) -> None:
        if not self._pre_suggestion:
            return
        pre = dict(self._pre_suggestion)
        self._set_mode(pre["mode"])
        self.split_editor.set_suggestion(pre["split_variants"],
                                         pre["split_rejected"], emit=False)
        self.split_editor.set_suggested(False)
        self._split_note = pre["split_note"]
        self.unified_editor.set_data(pre["unified_preferred"], pre["unified_note"])
        self._suggestion = None
        self._pre_suggestion = None
        self._analysis_state = "idle"
        self._analysis_error = ""
        self._dirty = bool(pre["dirty"])
        self._sync()

    def _retry_analysis(self) -> None:
        if self._analyzing or self._busy:
            return
        self._analysis_state = "idle"
        self._analysis_error = ""
        self._analyze_clicked()

    def _adjust_cap(self) -> None:
        if callable(self._on_adjust_cap):
            self._on_adjust_cap()

    def fail_analysis(self, error: str) -> None:
        self._analyzing = False
        message = str(error or "")
        self._analysis_state = ("cap" if ("上限" in message or "cap" in message.casefold())
                                else "failed")
        self._analysis_error = message
        self._sync()
        self._focus_for_analysis(False)

    # ---------------------------------------------------------------- header
    def _navigate(self, delta: int) -> None:
        if self._busy:
            return
        target = self._index + int(delta)
        if not 0 <= target < len(self._cards):
            return
        if self._dirty:
            choice = self._ask_unsaved()
            if choice == "save":
                self._after_save_action = lambda: self._navigate_force(target)
                self.saveRequested.emit(self.card(), self.fields())
                return
            if choice != "discard":
                return
        self._navigate_force(target)

    def _navigate_force(self, index: int) -> None:
        if not 0 <= index < len(self._cards):
            return
        self._index = index
        self._load_card()

    def _refresh_clicked(self) -> None:
        if self._busy:
            return
        if self._dirty:
            choice = self._ask_unsaved()
            if choice == "save":
                self._after_save_action = self._emit_refresh
                self.saveRequested.emit(self.card(), self.fields())
                return
            if choice != "discard":
                return
        self._emit_refresh()

    def _emit_refresh(self) -> None:
        self.refreshRequested.emit()

    def _exceptions_clicked(self) -> None:
        if self._busy or not self.card():
            return
        dialog = _ExceptionsDialog(self.card(), self._exceptions, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._exceptions = dialog.exceptions()
            self._dirty = True
            self._snapshot = None
            self._sync()

    def _split_clicked(self) -> None:
        if self._busy or not self.card():
            return
        if self._dirty:
            choice = self._ask_unsaved()
            if choice == "save":
                self._after_save_action = self._open_split_dialog
                self.saveRequested.emit(self.card(), self.fields())
                return
            if choice != "discard":
                return
        self._open_split_dialog()

    def _open_split_dialog(self) -> None:
        if self._busy or not self.card():
            return
        members = list(self.card().get("members") or [])
        if len(members) < 2:
            return
        dialog = _SplitDialog(members, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            first, second = dialog.forms()
            self.splitRequested.emit(self.card(), first, second)

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self._sync()

    # ---------------------------------------------------------------- closing
    def _ask_unsaved(self) -> str:
        if not self._dirty:
            return "discard"
        choice = _UnsavedDialog.ask(self)
        if choice == "save":
            if self._busy or self._running or self._problem is not None:
                self._sync()
                return "cancel"
        return choice

    def reject(self) -> None:
        if self._busy:
            return
        if not self._allow_close and self._dirty:
            choice = self._ask_unsaved()
            if choice == "save":
                self._close_after_save = True
                self.saveRequested.emit(self.card(), self.fields())
                return
            if choice != "discard":
                return
        self._allow_close = True
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if self._allow_close:
            super().closeEvent(event)
            return
        if self._busy:
            event.ignore()
            return
        if self._dirty:
            choice = self._ask_unsaved()
            if choice == "save":
                self._close_after_save = True
                self.saveRequested.emit(self.card(), self.fields())
                event.ignore()
                return
            if choice != "discard":
                event.ignore()
                return
        self._allow_close = True
        super().closeEvent(event)


def open_concept_workflow(window):
    """One on-demand async entry; no book scans in the workbench poll loop."""
    from . import adapter
    job_id = window._current_job_id
    if not job_id:
        return

    def opened(view):
        if job_id != window._current_job_id:
            return
        adjust = None
        controller = getattr(window, "usage_cap_ui", None) or getattr(
            window, "_usage_cap_ui", None)
        if controller is None and getattr(window, "workbench", None) is not None:
            try:
                from . import usage_cap_ui
                usage_cap_ui.ensure_workbench(window, window.workbench)
            except Exception:  # noqa: BLE001 - the notice still works without it
                pass
            controller = getattr(window, "usage_cap_ui", None) or getattr(
                window, "_usage_cap_ui", None)
        opener = getattr(controller, "open_raise_dialog", None)
        if callable(opener):
            def adjust():
                opener(job_id, at_cap=True)
        dialog = ConceptDecisionDialog(
            view, window, job_id=job_id,
            config=getattr(window, "config", None), on_adjust_cap=adjust)

        # Resolve the dialog through a weakref and check the C++ object is still
        # alive before touching it: the async runner callbacks can fire after
        # `deleteLater()` and stale PySide wrappers crash (SIGSEGV).
        dialog_ref = weakref.ref(dialog)

        def live():
            candidate = dialog_ref()
            if candidate is None or not Shiboken.isValid(candidate):
                return None
            if job_id != getattr(window, "_current_job_id", job_id):
                return None
            return candidate

        def run(fn, *args, done, failure=None, label=None, busy=True):
            current = live()
            if current is None:
                return
            if busy:
                current.set_busy(True)

            def success(result):
                target = live()
                if target is None:
                    return
                if busy:
                    target.set_busy(False)
                done(target, result)
                window.refresh_workbench(force=True)

            def failed(error, _detail):
                target = live()
                if target is None:
                    return
                if busy:
                    target.set_busy(False)
                if failure is not None:
                    failure(target, error)
                else:
                    target.show_error(error)
                window.refresh_workbench(force=True)

            window.runner.submit(fn, job_id, *args, on_done=success,
                                 on_error=failed,
                                 label=label or i18n.tr("译名判断"))

        dialog.saveRequested.connect(lambda card, fields: run(
            _backend.save_decision, card, fields,
            done=lambda d, result: d._save_finished(result),
            failure=lambda d, error: d.save_failed(error)))

        def refresh():
            current = live()
            if current is None:
                return
            run(_backend.dialog_view, current._card_id(),
                done=lambda d, result: d.set_view(result))

        dialog.refreshRequested.connect(refresh)

        def load_detail(card_id, token):
            current = live()
            if current is None:
                return
            card = current._card_for_id(card_id)
            if not card:
                return

            def success(result):
                target = live()
                if target is None:
                    return
                target.receive_card_detail(result, card_id, token)

            def failed(error, _detail):
                target = live()
                if target is None:
                    return
                target.receive_card_detail(
                    {"card_id": card_id, "error": error}, card_id, token)

            window.runner.submit(_backend.card_detail, job_id, card_id, card,
                                 current._state_revision,
                                 on_done=success, on_error=failed,
                                 label="concept-detail")

        dialog.detailRequested.connect(load_detail)
        dialog.previewRequested.connect(lambda card: run(
            _backend.preview_revision, card,
            done=lambda d, result: d.set_preview(result),
            failure=lambda d, error: d.show_error(error)))
        dialog.applyRequested.connect(lambda snapshot, selected: run(
            _backend.apply_revision, snapshot, selected,
            done=lambda d, result: d._apply_finished(result),
            failure=lambda d, error: d.show_error(error)))

        def analyze(card):
            current = live()
            if current is None:
                return

            def success(result):
                target = live()
                if target is None:
                    return
                target.apply_analysis_result(result, str(card.get("card_id") or ""))

            def failed(error, _detail):
                target = live()
                if target is None:
                    return
                target.fail_analysis(error)

            window.runner.submit(_backend.analyze_card, job_id, card, dialog._config,
                                 on_done=success, on_error=failed,
                                 label=i18n.tr("分析用例"))

        dialog.analyzeRequested.connect(analyze)

        def split(card, a, b):
            run(_backend.split_concept, card, a, b,
                done=lambda d, result: d.set_view(result))

        dialog.splitRequested.connect(split)
        dialog.exec()
        dialog.deleteLater()

    window._run_with_busy(i18n.tr("译名判断"), i18n.tr("正在读取概念与译文…"),
                          adapter.concept_workflow_view, job_id, on_done=opened,
                          for_job=job_id)
