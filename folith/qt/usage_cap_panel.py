"""Prepare-page usage-cap row and its small inline panel.

Only the calls and tokens caps live here, and the multiplier helper fills only
the calls cap.
"""
from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)

from folith.application import task_setup

from . import i18n, icons, style as style_module, theme as theme_module


def cap_summary(caps: Mapping[str, Any] | None) -> str:
    """Short row text for a cap record (factory default: unlimited)."""
    try:
        normalized = task_setup.normalize_usage_caps(caps)
    except ValueError:
        normalized = None
    if not normalized:
        return i18n.tr('不限')
    parts: list[str] = []
    if normalized.get("max_calls"):
        parts.append(i18n.tr('{v0} 次', v0=f"{int(normalized['max_calls']):,}"))
    if normalized.get("max_tokens"):
        parts.append(i18n.tr('{v0} token',
                             v0=f"{int(normalized['max_tokens']):,}"))
    return " · ".join(parts)


def _parse_cap_text(text: str) -> int | None:
    """Blank means unlimited; zero/negative/non-digits are rejected."""
    raw = str(text or "").strip().replace(",", "")
    if not raw:
        return None
    if not raw.isdigit() or int(raw) <= 0:
        raise ValueError(i18n.tr('请输入正整数，留空表示不限。'))
    return int(raw)


def _cap_field_text(value: Any) -> str:
    return "" if not value else str(int(value))


class UsageCapValue(QWidget):
    """Right-aligned clickable row value: ``不限`` / ``40 次`` + chevron."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme_module.SPACE["xxs"])
        row.addStretch(1)
        self.label = QLabel(i18n.tr('不限'))
        self.label.setObjectName("rowValue")
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.chevron = icons.IconLabel("chevron-down", 13, "text-muted",
                                       parent=self)
        row.addWidget(self.chevron, 0, Qt.AlignmentFlag.AlignVCenter)
        self.setAccessibleName(i18n.tr('用量上限'))

    def text(self) -> str:
        return self.label.text()

    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self.label.setText(str(text or ""))
        self.setAccessibleDescription(self.label.text())

    def set_expanded(self, opened: bool) -> None:
        self.chevron.set_icon("chevron-up" if opened else "chevron-down",
                              "text-muted")

    def click(self) -> None:
        self.clicked.emit()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
                event.position().toPoint()):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class UsageCapEditor(QFrame):
    """The small panel opened from the prepare page's usage-cap row."""

    changed = Signal()
    doneRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("usageCapPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._caps: dict[str, Any] | None = None
        self._estimate_calls = 0
        self._syncing = False
        self._invalid_field_name = ""
        self.reason = ""

        layout = QVBoxLayout(self)
        sp = theme_module.SPACE
        layout.setContentsMargins(sp["md"], sp["sm"], sp["md"], sp["md"])
        layout.setSpacing(sp["xs"])

        self.title_label = QLabel(i18n.tr('用量上限'))
        self.title_label.setObjectName("usageCapTitle")
        layout.addWidget(self.title_label)
        self.description_label = QLabel(i18n.tr(
            '到 80% 提醒你，到上限停下，译好的都保留。'))
        self.description_label.setObjectName("hint")
        self.description_label.setWordWrap(True)
        layout.addWidget(self.description_label)

        self.calls_field, self.calls_edit = self._number_field(
            i18n.tr('最多调用次数'), i18n.tr('次'))
        self.tokens_field, self.tokens_edit = self._number_field(
            i18n.tr('最多 token'), i18n.tr('token'), maximum=2_000_000_000)
        layout.addWidget(self.calls_field)
        layout.addWidget(self.tokens_field)
        self.calls_edit.textChanged.connect(self._edited)
        self.tokens_edit.textChanged.connect(self._edited)

        hint_row = QHBoxLayout()
        layout.addLayout(hint_row)
        hint_row.setContentsMargins(0, 0, 0, 0)
        hint_row.setSpacing(sp["sm"])
        self.hint_label = QLabel("")
        self.hint_label.setObjectName("hint")
        self.hint_label.setWordWrap(True)
        hint_row.addWidget(self.hint_label, 1)
        self.fill_button = QPushButton(i18n.tr('按预计的 1.5 倍填'))
        style_module.set_button(self.fill_button, "plain", small=True)
        self.fill_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fill_button.clicked.connect(self.apply_multiplier)
        self.fill_button.setAccessibleName(i18n.tr('按预计的 1.5 倍填'))
        hint_row.addWidget(self.fill_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.retry_label = QLabel(i18n.tr('失败重试也算次数。'))
        self.retry_label.setObjectName("hint")
        self.retry_label.setWordWrap(True)
        layout.addWidget(self.retry_label)

        self.note_label = QLabel("")
        self.note_label.setObjectName("usageCapNote")
        self.note_label.setWordWrap(True)
        self.note_label.setVisible(False)
        layout.addWidget(self.note_label)

        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.setContentsMargins(0, sp["xxs"], 0, 0)
        actions.setSpacing(sp["sm"])
        self.unset_button = QPushButton(i18n.tr('不设上限'))
        style_module.set_button(self.unset_button, "plain", small=True)
        self.unset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.unset_button.clicked.connect(self._unset)
        actions.addWidget(self.unset_button)
        actions.addStretch(1)
        self.done_button = QPushButton(i18n.tr('完成'))
        style_module.set_button(self.done_button, "secondary", small=True)
        self.done_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.done_button.clicked.connect(self.doneRequested.emit)
        actions.addWidget(self.done_button)

    def _number_field(self, label: str, suffix: str,
                      maximum: int = 10_000_000) -> tuple[QWidget, QLineEdit]:
        holder = QWidget(self)
        line = QHBoxLayout(holder)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(theme_module.SPACE["sm"])
        caption = QLabel(label)
        caption.setObjectName("rowTitle")
        line.addWidget(caption, 1)
        edit = QLineEdit()
        edit.setPlaceholderText(i18n.tr('不限'))
        edit.setAccessibleName(label)
        edit.setMaxLength(12)
        edit.setValidator(QIntValidator(1, maximum, edit))
        edit.setFixedWidth(120)
        edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        line.addWidget(edit, 0)
        unit = QLabel(suffix)
        unit.setObjectName("hint")
        unit.setFixedWidth(64)
        line.addWidget(unit, 0, Qt.AlignmentFlag.AlignVCenter)
        edit.setMinimumWidth(96)
        return holder, edit

    # -- state ------------------------------------------------------------
    @property
    def caps(self) -> dict[str, Any] | None:
        return dict(self._caps) if self._caps else None

    def set_estimate(self, calls: int) -> None:
        self._estimate_calls = max(0, int(calls or 0))
        if self._estimate_calls:
            self.hint_label.setText(i18n.tr(
                '预计约 {v0} 次', v0=f"{self._estimate_calls:,}"))
        else:
            self.hint_label.setText(i18n.tr('还没有预估'))

    def set_caps(self, caps: Mapping[str, Any] | None, *,
                 note: str = "", error: bool = False,
                 reason: str = "") -> None:
        try:
            normalized = task_setup.normalize_usage_caps(caps)
        except ValueError:
            normalized = None
        self._caps = normalized
        self._invalid_field_name = ""
        self.reason = str(reason or "")
        self._syncing = True
        try:
            calls = (normalized or {}).get("max_calls")
            tokens = (normalized or {}).get("max_tokens")
            if _cap_field_text(calls) != self.calls_edit.text():
                self.calls_edit.setText(_cap_field_text(calls))
            if _cap_field_text(tokens) != self.tokens_edit.text():
                self.tokens_edit.setText(_cap_field_text(tokens))
        finally:
            self._syncing = False
        self._set_note(note, error=error)

    def _set_note(self, text: str, *, error: bool = False) -> None:
        self.note_label.setText(str(text or ""))
        self.note_label.setProperty("error", "true" if error else "false")
        style_module.repolish(self.note_label)
        self.note_label.setVisible(bool(str(text or "").strip()))

    def _edited(self, *_args) -> None:
        if self._syncing:
            return
        field, error = self._validation()
        if field:
            self._invalid_field_name = field
            self.reason = ""
            self._set_note(error, error=True)
            self.changed.emit()
            return
        self._invalid_field_name = ""
        self.reason = ""
        calls = _parse_cap_text(self.calls_edit.text())
        tokens = _parse_cap_text(self.tokens_edit.text())
        caps = ({"max_calls": calls, "max_tokens": tokens}
                if calls is not None or tokens is not None else None)
        self._caps = caps
        self._set_note("")
        self.changed.emit()

    def _validation(self) -> tuple[str, str]:
        for field, edit in (("calls", self.calls_edit),
                            ("tokens", self.tokens_edit)):
            try:
                _parse_cap_text(edit.text())
            except ValueError as exc:
                return field, str(exc)
        return "", ""

    def invalid_field(self) -> str:
        return self._validation()[0] or self._invalid_field_name

    def invalid(self) -> bool:
        return bool(self._validation()[0])

    def focus_invalid(self) -> None:
        field = self._validation()[0] or self._invalid_field_name or "calls"
        edit = self.calls_edit if field == "calls" else self.tokens_edit
        edit.setFocus(Qt.FocusReason.OtherFocusReason)
        edit.selectAll()

    def apply_multiplier(self) -> bool:
        """Fill only the calls cap from the current strategy estimate."""
        estimate = self._estimate_calls
        if estimate <= 0:
            self.set_caps(None, note=i18n.tr(
                '没有预估，暂不设上限；开始前可手动填写。'), error=True,
                reason="no_estimate")
            self.changed.emit()
            return False
        calls = task_setup.calls_cap_for_multiplier(estimate, 1.5)
        if calls is None:
            self.set_caps(None, note=i18n.tr(
                '没有预估，暂不设上限；开始前可手动填写。'), error=True,
                reason="no_estimate")
            self.changed.emit()
            return False
        self._syncing = True
        try:
            self.calls_edit.setText(str(int(calls)))
        finally:
            self._syncing = False
        field, error = self._validation()
        if field:
            self._invalid_field_name = field
            self.reason = ""
            self._set_note(error, error=True)
            self.changed.emit()
            return False
        self._invalid_field_name = ""
        self.reason = ""
        tokens = _parse_cap_text(self.tokens_edit.text())
        self._caps = {"max_calls": int(calls), "max_tokens": tokens}
        self._set_note(i18n.tr('已按预计的 1.5 倍填入 {v0} 次',
                               v0=f"{int(calls):,}"))
        self.changed.emit()
        return True

    def _unset(self) -> None:
        self.set_caps(None)
        self.changed.emit()
        self.doneRequested.emit()
