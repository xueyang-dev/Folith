"""Prepare-page usage cap: a small drop-down, and the numbers behind it.

* :class:`UsageCapChoice` — 不限 / 固定次数 / 按预估;
* :class:`UsageCapEditor` — the calls and tokens caps, shown for the last two.
  The estimate helper fills only the calls cap.
"""
from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QSizePolicy, QVBoxLayout, QWidget,
)

from folith.application import task_setup

from . import i18n, style as style_module, theme as theme_module
from .pair_grid import PairGrid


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


class UsageCapChoice(style_module.ComboBox):
    """不限 / 固定次数 / 按预估."""

    UNLIMITED, FIXED, ESTIMATE = "", "fixed", "estimate"
    #: Only the user's own pick; :meth:`set_value` stays silent.
    changed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        for label, value in ((i18n.tr('不限'), self.UNLIMITED), (i18n.tr('固定次数'), self.FIXED),
                             (i18n.tr('按预估'), self.ESTIMATE)):
            self.addItem(label, value)
        self.setItemData(self.findData(self.ESTIMATE), i18n.tr('按预计的 1.5 倍填'),
                         Qt.ItemDataRole.ToolTipRole)
        self.setAccessibleName(i18n.tr('用量上限'))
        self.activated.connect(lambda _index: self.changed.emit(self.value()))

    def value(self) -> str:
        return str(self.currentData() or "")

    def set_value(self, value: str) -> None:
        self.setCurrentIndex(max(0, self.findData(value)))


class UsageCapEditor(QWidget):
    """The two numbers under the usage-cap choice, and one line with the estimate."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._caps: dict[str, Any] | None = None
        self._estimate_calls = 0
        #: 「按预计的 1.5 倍填入」之后的那半句；数字被改掉就不再写。
        self._filled = ""
        self._syncing = False
        self._invalid_field_name = ""
        self.reason = ""
        #: 现在的数字是用户亲手输入的（而不是按预估填的、或从任务里读回来的）。
        self.typed = False

        layout = QVBoxLayout(self)
        sp = theme_module.SPACE
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(sp["sm"])

        self.calls_field, self.calls_edit = self._number_field(
            i18n.tr('最多调用次数'), i18n.tr('次'))
        self.tokens_field, self.tokens_edit = self._number_field(
            i18n.tr('最多 token'), i18n.tr('token'), maximum=2_000_000_000)
        self.fields = PairGrid(row_gap=sp["sm"])
        layout.addWidget(self.fields)
        # 单位一样宽，排成一列时两个输入框才对得齐。
        units = [field.findChild(QLabel, "rowHint") for field in (self.calls_field, self.tokens_field)]
        for unit in units:
            unit.setMinimumWidth(max(each.sizeHint().width() for each in units))
        # 两项要么并排、要么都占整行：只有一项退回整行时，输入框会错开。
        fields = (self.calls_field, self.tokens_field)
        for field in fields:
            self.fields.add(field, need=lambda: max(
                max(each.minimumWidth(), each.minimumSizeHint().width()) for each in fields))
        self.calls_edit.textChanged.connect(self._edited)
        self.tokens_edit.textChanged.connect(self._edited)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("rowHint")
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.hint_label)
        self.set_estimate(0)

        self.note_label = QLabel("")
        self.note_label.setObjectName("usageCapNote")
        self.note_label.setWordWrap(True)
        self.note_label.setVisible(False)
        layout.addWidget(self.note_label)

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
        unit.setObjectName("rowHint")
        line.addWidget(unit, 0, Qt.AlignmentFlag.AlignVCenter)
        edit.setMinimumWidth(96)
        return holder, edit

    # -- state ------------------------------------------------------------
    @property
    def caps(self) -> dict[str, Any] | None:
        return dict(self._caps) if self._caps else None

    def set_estimate(self, calls: int) -> None:
        self._estimate_calls = max(0, int(calls or 0))
        self._sync_hint()

    def _sync_hint(self) -> None:
        estimate = (i18n.tr('预计约 {v0} 次', v0=f"{self._estimate_calls:,}")
                    if self._estimate_calls else i18n.tr('还没有预估'))
        self.hint_label.setText(" · ".join(part for part in (estimate, self._filled) if part))

    def set_caps(self, caps: Mapping[str, Any] | None, *,
                 note: str = "", error: bool = False,
                 reason: str = "") -> None:
        try:
            normalized = task_setup.normalize_usage_caps(caps)
        except ValueError:
            normalized = None
        self._caps = normalized
        self.typed = False
        self._filled = ""
        self._sync_hint()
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
        self.typed = True
        self._filled = ""
        self._sync_hint()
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
        self.typed = False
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
        self._filled = i18n.tr('已按预计的 1.5 倍填入 {v0} 次', v0=f"{int(calls):,}")
        self._sync_hint()
        self._set_note("")
        self.changed.emit()
        return True

    def unset(self) -> None:
        self.set_caps(None)
        self.changed.emit()
