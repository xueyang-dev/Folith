"""Translation-time usage-cap surfaces: 80% reminder, cap stop, raise & continue.

The numbers come from :mod:`folith.usage_caps` and the task runtime view; this
module only renders them and never invents counts of its own.
"""
from __future__ import annotations

import math
from typing import Any, Mapping

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
    QWidget,
)

from folith import usage_caps

from . import components, i18n, icons, style as style_module, theme as theme_module


def is_cap_stopped_runtime(runtime: Mapping[str, Any] | None) -> bool:
    """Whether a runtime view (or raw runtime record) is paused at the cap."""
    if not isinstance(runtime, Mapping):
        return False
    candidate = runtime
    nested = runtime.get("runtime")
    if isinstance(nested, Mapping):
        candidate = nested
    status = str(candidate.get("status") or runtime.get("status") or "")
    error = candidate.get("error")
    if not isinstance(error, Mapping) and candidate is not runtime:
        error = runtime.get("error")
    if not isinstance(error, Mapping):
        error = None
    if error is not None and str(error.get("type") or "") == "UsageCapReachedError":
        return True
    return status == "paused" and str(
        candidate.get("phase_label") or "") == "用量到上限已暂停"


def cap_snapshot(job_id: str) -> dict[str, Any]:
    """Immutable snapshot for the panels/banner (never raises for corruption)."""
    result: dict[str, Any] = {
        "configured": False, "corrupt": False, "max_calls": None,
        "max_tokens": None, "calls": 0, "tokens": 0, "fraction": 0.0,
        "warning": False, "warned": False, "exceeded": False,
    }
    if not job_id:
        return result
    try:
        data = usage_caps.status(job_id)
    except usage_caps.UsageCapReachedError:
        result.update(configured=True, corrupt=True, warning=True,
                      exceeded=True)
        return result
    if not isinstance(data, Mapping):
        return result
    max_calls = data.get("max_calls")
    max_tokens = data.get("max_tokens")
    calls = int(data.get("calls") or 0)
    tokens = int(data.get("tokens") or 0)
    fractions = []
    if max_calls:
        fractions.append(calls / float(max_calls))
    if max_tokens:
        fractions.append(tokens / float(max_tokens))
    fraction = max(fractions or [0.0])
    result.update(
        configured=True, max_calls=max_calls, max_tokens=max_tokens,
        calls=calls, tokens=tokens, fraction=fraction,
        warning=fraction >= usage_caps.WARN_AT,
        warned=bool(data.get("warned")), exceeded=fraction >= 1.0)
    return result


def cap_segments(state: Mapping[str, Any] | None) -> tuple[int, int]:
    """(translated, total) segment counts for the stop sentence."""
    state = state if isinstance(state, Mapping) else {}
    pairs = list(state.get("pairs") or [])
    total = len(pairs) or len(list(state.get("paras") or []))
    done = sum(1 for pair in pairs
               if isinstance(pair, Mapping)
               and str(pair.get("target") or "").strip())
    return done, total


def _formatted(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value or "")


def cap_usage_parts(snapshot: Mapping[str, Any]) -> str:
    parts: list[str] = []
    if snapshot.get("max_calls"):
        parts.append(i18n.tr(
            '已用 {v0} / {v1} 次调用',
            v0=_formatted(snapshot.get("calls")),
            v1=_formatted(snapshot.get("max_calls"))))
    if snapshot.get("max_tokens"):
        parts.append(i18n.tr(
            '已用 {v0} / {v1} token',
            v0=_formatted(snapshot.get("tokens")),
            v1=_formatted(snapshot.get("max_tokens"))))
    return " · ".join(parts)


class UsageCapBanner(QFrame):
    """Inline strip below the workbench header for the 80% warning / cap stop."""

    adjustRequested = Signal(str, bool)
    dismissRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("usageCapBanner")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._job_id = ""
        self._mode = ""
        self._snapshot: dict[str, Any] = {}
        self._done = 0
        self._total = 0
        self._signature: tuple = ()
        sp = theme_module.SPACE
        row = QHBoxLayout(self)
        row.setContentsMargins(sp["md"], sp["xs"], sp["md"], sp["xs"])
        row.setSpacing(sp["sm"])
        self.icon = icons.IconLabel("sliders", 16, "warning", parent=self)
        row.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        row.addLayout(text, 1)
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(0)
        self.title_label = QLabel("")
        self.title_label.setObjectName("usageCapTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_label = QLabel("")
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_label.setWordWrap(True)
        style_module.set_text_role(self.detail_label, "body")
        text.addWidget(self.title_label)
        text.addWidget(self.detail_label)
        self.progress = components.ProgressLine(0, token="warning")
        self.progress.setFixedWidth(120)
        self.progress.setFixedHeight(5)
        row.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignVCenter)
        self.action_button = QPushButton("")
        self.action_button.setCursor(Qt.CursorShape.PointingHandCursor)
        style_module.set_button(self.action_button, "secondary", small=True)
        self.action_button.clicked.connect(self._emit_action)
        row.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.dismiss_button = QPushButton(i18n.tr('知道了'))
        self.dismiss_button.setCursor(Qt.CursorShape.PointingHandCursor)
        style_module.set_button(self.dismiss_button, "plain", small=True)
        self.dismiss_button.clicked.connect(self._emit_dismiss)
        row.addWidget(self.dismiss_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

    @property
    def job_id(self) -> str:
        return self._job_id

    @property
    def mode(self) -> str:
        """``"warning"``, ``"cap"``, or empty when hidden."""
        return self._mode

    def _emit_action(self) -> None:
        if self._job_id:
            self.adjustRequested.emit(self._job_id, self._mode == "cap")

    def _emit_dismiss(self) -> None:
        if self._job_id:
            self.dismissRequested.emit(self._job_id)

    def show_warning(self, job_id: str, snapshot: Mapping[str, Any]) -> None:
        signature = ("warning", str(job_id),
                     tuple(sorted(dict(snapshot or {}).items())))
        if (signature == self._signature and self.isVisible()
                and self._mode == "warning"):
            return
        self._signature = signature
        self._job_id = str(job_id)
        self._mode = "warning"
        self._snapshot = dict(snapshot or {})
        self._done, self._total = 0, 0
        self.icon.hide()
        self.title_label.hide()
        if self._snapshot.get("corrupt"):
            self.detail_label.setText(i18n.tr(
                '用量上限记录已损坏；请重新设置上限后继续。'))
        else:
            usage = cap_usage_parts(self._snapshot)
            self.detail_label.setText(i18n.tr('{v0}，到上限会停下', v0=usage))
        self.progress.set_value(round(
            max(0.0, min(1.0, float(self._snapshot.get("fraction") or 0.0)))
            * 100))
        self.progress.show()
        self.action_button.setText(i18n.tr('调整上限'))
        self.action_button.setAccessibleName(i18n.tr('调整上限'))
        style_module.set_button(self.action_button, "secondary", small=True)
        self.dismiss_button.setVisible(True)
        self.setAccessibleName(self.detail_label.text())
        self.show()

    def show_cap(self, job_id: str, snapshot: Mapping[str, Any], *,
                 done: int, total: int) -> None:
        signature = ("cap", str(job_id), int(done or 0), int(total or 0),
                     tuple(sorted(dict(snapshot or {}).items())))
        if (signature == self._signature and self.isVisible()
                and self._mode == "cap"):
            return
        self._signature = signature
        self._job_id = str(job_id)
        self._mode = "cap"
        self._snapshot = dict(snapshot or {})
        self._done, self._total = int(done or 0), int(total or 0)
        self.icon.set_icon("alert", "warning")
        self.icon.show()
        self.title_label.setText(i18n.tr('已到用量上限'))
        self.title_label.show()
        self.progress.hide()
        if (self._snapshot.get("max_calls")
                and (not self._snapshot.get("max_tokens")
                     or self._snapshot.get("calls", 0) >= self._snapshot.get(
                         "max_calls"))):
            detail = i18n.tr(
                '已用满 {v0} 次调用，翻译停下了。译好的 {v1} 段都在。',
                v0=_formatted(self._snapshot.get("max_calls")),
                v1=_formatted(self._done))
        elif self._snapshot.get("max_tokens"):
            detail = i18n.tr(
                '已用满 {v0} token，翻译停下了。译好的 {v1} 段都在。',
                v0=_formatted(self._snapshot.get("max_tokens")),
                v1=_formatted(self._done))
        else:
            detail = i18n.tr('翻译停下了。译好的 {v0} 段都在。',
                             v0=_formatted(self._done))
        self.detail_label.setText(detail)
        self.action_button.setText(i18n.tr('调高并继续'))
        self.action_button.setAccessibleName(i18n.tr('调高并继续'))
        style_module.set_button(self.action_button, "primary", small=True)
        self.dismiss_button.setVisible(False)
        self.setAccessibleName(
            f"{self.title_label.text()} · {self.detail_label.text()}")
        self.show()

    def clear(self) -> None:
        self._job_id = ""
        self._mode = ""
        self._snapshot = {}
        self._signature = ()
        self.hide()


def _parse_dialog_cap(text: str) -> int | None:
    raw = str(text or "").strip().replace(",", "")
    if not raw:
        return None
    if not raw.isdigit() or int(raw) <= 0:
        raise ValueError(i18n.tr('请输入正整数。'))
    return int(raw)


def _raised_value(maximum: Any, used: Any) -> str:
    try:
        current = int(maximum or 0)
        spent = int(used or 0)
    except (TypeError, ValueError):
        current, spent = 0, 0
    if current <= 0:
        return ""
    suggested = max(math.ceil(current * 1.5), spent + 5)
    return str(suggested)


class UsageCapRaiseDialog(QDialog):
    """Small non-modal dialog that raises one task's caps."""

    submitted = Signal(str, object, object, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("promptDialog")
        self.setModal(False)
        self._job_id = ""
        self._snapshot: dict[str, Any] = {}
        self._at_cap = False
        self._done = 0
        self._total = 0
        sp = theme_module.SPACE
        layout = QVBoxLayout(self)
        layout.setContentsMargins(sp["lg"], sp["md"], sp["lg"], sp["md"])
        layout.setSpacing(sp["sm"])
        self.title_label = QLabel(i18n.tr('调整用量上限'))
        self.title_label.setObjectName("usageCapTitle")
        layout.addWidget(self.title_label)
        self.summary_label = QLabel("")
        self.summary_label.setWordWrap(True)
        style_module.set_text_role(self.summary_label, "body")
        layout.addWidget(self.summary_label)

        self.calls_row, self.calls_edit = self._cap_row(
            i18n.tr('最多调用次数'), i18n.tr('次'))
        self.tokens_row, self.tokens_edit = self._cap_row(
            i18n.tr('最多 token'), i18n.tr('token'))
        layout.addWidget(self.calls_row)
        layout.addWidget(self.tokens_row)

        self.note_label = QLabel(i18n.tr('译好的部分不会重译，也不会再占次数。'))
        self.note_label.setObjectName("hint")
        self.note_label.setWordWrap(True)
        layout.addWidget(self.note_label)
        self.error_label = QLabel("")
        self.error_label.setObjectName("usageCapNote")
        self.error_label.setProperty("error", "true")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        layout.addWidget(self.error_label)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addStretch(1)
        self.cancel_button = QPushButton(i18n.tr('取消'))
        style_module.set_button(self.cancel_button, "secondary", small=True)
        self.cancel_button.clicked.connect(self.close)
        actions.addWidget(self.cancel_button)
        self.confirm_button = QPushButton(i18n.tr('调高并继续'))
        style_module.set_button(self.confirm_button, "primary", small=True)
        self.confirm_button.clicked.connect(self.confirm)
        actions.addWidget(self.confirm_button)
        self.resize(420, 240)

    def _cap_row(self, label: str, suffix: str) -> tuple[QWidget, QLineEdit]:
        holder = QWidget(self)
        row = QHBoxLayout(holder)
        sp = theme_module.SPACE
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(sp["sm"])
        caption = QLabel(label)
        caption.setObjectName("fieldLabel")
        row.addWidget(caption, 1)
        edit = QLineEdit()
        edit.setPlaceholderText(i18n.tr('不限'))
        edit.setAccessibleName(label)
        edit.setMaxLength(12)
        edit.setValidator(QIntValidator(1, 10_000_000, edit))
        edit.setFixedWidth(110)
        edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(edit, 0)
        unit = QLabel(suffix)
        unit.setObjectName("hint")
        unit.setFixedWidth(64)
        row.addWidget(unit, 0)
        return holder, edit

    @property
    def job_id(self) -> str:
        return self._job_id

    @property
    def at_cap(self) -> bool:
        return self._at_cap

    def set_state(self, job_id: str, snapshot: Mapping[str, Any], *,
                  done: int, total: int, at_cap: bool) -> None:
        self._job_id = str(job_id or "")
        self._snapshot = dict(snapshot or {})
        self._done, self._total = int(done or 0), int(total or 0)
        self._at_cap = bool(at_cap)
        if at_cap:
            self.setWindowTitle(i18n.tr('调高用量上限'))
            self.title_label.setText(i18n.tr('调高用量上限'))
            self.confirm_button.setText(i18n.tr('调高并继续'))
            calls = _raised_value(self._snapshot.get("max_calls"),
                                  self._snapshot.get("calls"))
            tokens = _raised_value(self._snapshot.get("max_tokens"),
                                   self._snapshot.get("tokens"))
        else:
            self.setWindowTitle(i18n.tr('调整用量上限'))
            self.title_label.setText(i18n.tr('调整用量上限'))
            self.confirm_button.setText(i18n.tr('保存上限'))
            calls = (str(self._snapshot.get("max_calls"))
                     if self._snapshot.get("max_calls") else "")
            tokens = (str(self._snapshot.get("max_tokens"))
                      if self._snapshot.get("max_tokens") else "")
        self.calls_edit.setText(calls)
        self.tokens_edit.setText(tokens)
        used = cap_usage_parts(self._snapshot)
        if self._snapshot.get("max_calls"):
            summary = i18n.tr(
                '已用 {v0} 次，译好 {v1} / {v2} 段。',
                v0=_formatted(self._snapshot.get("calls")),
                v1=_formatted(done), v2=_formatted(total))
        elif self._snapshot.get("max_tokens"):
            summary = i18n.tr(
                '已用 {v0} token，译好 {v1} / {v2} 段。',
                v0=_formatted(self._snapshot.get("tokens")),
                v1=_formatted(done), v2=_formatted(total))
        else:
            summary = i18n.tr('译好 {v0} / {v1} 段。',
                             v0=_formatted(done), v1=_formatted(total))
        self.summary_label.setText(summary)
        self.summary_label.setToolTip(used)
        self.note_label.setVisible(bool(at_cap))
        self.hide_error()

    def hide_error(self) -> None:
        self.error_label.hide()
        self.error_label.setText("")

    def show_error(self, message: str) -> None:
        self.error_label.setText(str(message or ""))
        self.error_label.show()

    def values(self) -> tuple[int | None, int | None]:
        calls = _parse_dialog_cap(self.calls_edit.text())
        tokens = _parse_dialog_cap(self.tokens_edit.text())
        return calls, tokens

    def confirm(self) -> bool:
        if not self._job_id:
            return False
        try:
            calls, tokens = self.values()
        except ValueError as exc:
            self.show_error(str(exc))
            return False
        used_calls = int(self._snapshot.get("calls") or 0)
        used_tokens = int(self._snapshot.get("tokens") or 0)
        if calls is not None and calls <= used_calls:
            self.show_error(i18n.tr(
                '请输入大于已用次数的上限，留空表示不限。'))
            return False
        if tokens is not None and tokens <= used_tokens:
            self.show_error(i18n.tr(
                '请输入大于已用 token 的上限，留空表示不限。'))
            return False
        self.hide_error()
        self.submitted.emit(self._job_id, calls, tokens, self._at_cap)
        return True


class UsageCapUIController(QObject):
    """Owns the banner/dialog for one window and keeps them in sync."""

    def __init__(self, window: Any) -> None:
        super().__init__(window if isinstance(window, QObject) else None)
        self.window = window
        self.workbench: QWidget | None = None
        self.banner: UsageCapBanner | None = None
        self.dialog: UsageCapRaiseDialog | None = None
        self._dismissed_warnings: set[str] = set()
        self.last_error = ""
        self._header_touched = False
        self._start_hidden_by_cap = False
        self._start_visible_before_cap = False
        self._header_timer = QTimer(self)
        self._header_timer.setSingleShot(True)
        self._header_timer.setInterval(0)
        self._header_timer.timeout.connect(self._apply_header)

    def install_workbench(self, bench: QWidget) -> QWidget:
        if self.workbench is bench and self.banner is not None:
            return bench
        self.workbench = bench
        banner = UsageCapBanner(bench)
        self.banner = banner
        banner.adjustRequested.connect(self.open_raise_dialog)
        banner.dismissRequested.connect(self.dismiss_warning)
        bench.usage_cap_banner = banner
        bench.usage_cap_ui = self
        body = getattr(bench, "_body", None)
        if body is not None:
            body.insertWidget(0, banner)
        signal = getattr(bench, "runtimeRendered", None)
        if signal is not None:
            signal.connect(self.sync_current)
        back = getattr(bench, "backRequested", None)
        connect = getattr(back, "connect", None)
        if callable(connect):
            connect(self._close_open_dialog)
        return bench

    def _close_open_dialog(self) -> None:
        if self.dialog is not None:
            self.dialog.hide()

    def _window_job_id(self) -> str | None:
        for name in ("_current_job_id", "current_job_id"):
            if hasattr(self.window, name):
                return str(getattr(self.window, name) or "")
        return None

    def on_task_switched(self, job_id: str) -> None:
        """Close a non-modal raise dialog that belongs to another task."""
        job_id = str(job_id or "")
        dialog = self.dialog
        if dialog is not None and dialog.job_id and dialog.job_id != job_id:
            dialog.hide()

    def _ensure_dialog(self) -> UsageCapRaiseDialog:
        if self.dialog is None:
            parent = self.window if isinstance(self.window, QWidget) else None
            dialog = UsageCapRaiseDialog(parent)
            dialog.submitted.connect(self._on_submitted)
            self.dialog = dialog
        return self.dialog

    def sync_current(self) -> None:
        from shiboken6 import isValid

        bench = self.workbench
        if bench is None:
            return
        try:
            alive = bool(bench) and isValid(bench)
        except RuntimeError:
            return
        if not alive:
            return
        self.sync_workbench(bench, getattr(bench, "_state", {}) or {})

    def _task_started(self, state: Mapping[str, Any] | None) -> bool:
        state = state if isinstance(state, Mapping) else {}
        return bool(state.get("p1_done") or state.get("p2_done")
                    or state.get("pipeline_config") or state.get("source_paras")
                    or state.get("pairs"))

    def sync_workbench(self, bench: QWidget,
                       state: Mapping[str, Any] | None) -> dict[str, Any]:
        job_id = str(getattr(bench, "job_id", "") or "")
        self.on_task_switched(job_id)
        snapshot = cap_snapshot(job_id)
        runtime = getattr(bench, "_last_runtime", None) or {}
        banner = self.banner
        if banner is None or not job_id or not self._task_started(state):
            if banner is not None:
                banner.clear()
            try:
                bench._usage_cap_state = snapshot
            except Exception:  # noqa: BLE001 - test doubles may not store it
                pass
            self._sync_header()
            return snapshot
        try:
            bench._usage_cap_state = snapshot
        except Exception:  # noqa: BLE001
            pass
        runtime_status = str(runtime.get("status") or "")
        active = runtime_status in {
            "running", "waiting_external", "starting", "queued",
            "resume_requested", "pausing", "cancelling"}
        cap_reached = bool(snapshot.get("configured")) and (
            is_cap_stopped_runtime(runtime)
            or (snapshot.get("exceeded") and not active
                and runtime_status not in ("completed",)))
        if cap_reached:
            done, total = cap_segments(state)
            banner.show_cap(job_id, snapshot, done=done, total=total)
            self._sync_header()
            return snapshot
        if (snapshot.get("warning") and not snapshot.get("exceeded")
                and runtime_status not in ("completed", "failed", "cancelled")
                and job_id not in self._dismissed_warnings):
            banner.show_warning(job_id, snapshot)
            self._sync_header()
            return snapshot
        elif banner.mode:
            banner.clear()
        self._sync_header()
        return snapshot

    def dismiss_warning(self, job_id: str) -> None:
        job_id = str(job_id or "")
        if job_id:
            self._dismissed_warnings.add(job_id)
        if self.banner is not None and (
                not job_id or self.banner.job_id == job_id):
            self.banner.clear()
        self._sync_header()

    def open_raise_dialog(self, job_id: str, at_cap: bool = False
                          ) -> UsageCapRaiseDialog | None:
        job_id = str(job_id or "")
        if not job_id:
            return None
        snapshot = cap_snapshot(job_id)
        state: Mapping[str, Any] = {}
        if self.workbench is not None and str(
                getattr(self.workbench, "job_id", "") or "") == job_id:
            state = getattr(self.workbench, "_state", {}) or {}
        done, total = cap_segments(state)
        dialog = self._ensure_dialog()
        dialog.set_state(job_id, snapshot, done=done, total=total, at_cap=at_cap)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def _on_submitted(self, job_id: str, max_calls: Any, max_tokens: Any,
                      at_cap: bool) -> None:
        self.raise_and_continue(job_id, max_calls, max_tokens, at_cap=at_cap)

    def raise_and_continue(self, job_id: str, max_calls: Any, max_tokens: Any,
                           *, at_cap: bool = True) -> bool:
        job_id = str(job_id or "")
        if not job_id:
            return False
        window_job = self._window_job_id()
        opening = str(getattr(self.window, "_opening_job_id", "") or "")
        if window_job is not None and (
                window_job != job_id or (opening and opening != job_id)):
            message = i18n.tr(
                '当前任务已切换，未启动任何任务；请回到原任务后重试。')
            self.last_error = message
            if self.dialog is not None:
                self.dialog.show_error(message)
            return False
        self.last_error = ""
        try:
            saved = usage_caps.set_caps(
                job_id, max_calls=max_calls, max_tokens=max_tokens)
        except Exception as exc:  # noqa: BLE001 - surface the concrete reason
            if self.dialog is not None:
                self.dialog.show_error(str(exc))
            return False
        if not saved:
            if self.dialog is not None:
                self.dialog.show_error(i18n.tr('用量上限未能保存，请稍后重试。'))
            return False
        if self.dialog is not None:
            self.dialog.hide()
        if self.banner is not None:
            self.banner.clear()
        self._sync_header()
        window = self.window
        if at_cap:
            resume = getattr(window, "start_or_resume", None)
            if callable(resume):
                resume()
            else:
                continue_fn = getattr(window, "continue_job", None)
                if callable(continue_fn):
                    continue_fn()
        else:
            refresh = getattr(window, "refresh_workbench", None)
            if callable(refresh):
                refresh(force=True)
        return True

    def _sync_header(self) -> None:
        """Keep one solid primary action while the cap banner is visible."""
        self._header_timer.start()

    def _apply_header(self) -> None:
        from shiboken6 import isValid

        bench = self.workbench
        if bench is not None and not isValid(bench):
            self.workbench = None
            self.banner = None
            return
        if self.banner is not None and not isValid(self.banner):
            self.banner = None
            return
        header = getattr(bench, "header", None) if bench is not None else None
        if header is None or self.banner is None:
            return
        at_cap = self.banner.isVisible() and self.banner.mode == "cap"
        if not at_cap:
            # Views owns the normal emphasis; only restore what we disabled.
            if self._header_touched:
                self._header_touched = False
                self._set_start_enabled(True)
                if self._start_hidden_by_cap:
                    self._start_hidden_by_cap = False
                    self._set_start_visible(self._start_visible_before_cap)
                sync = getattr(bench, "_sync_header_actions", None)
                if callable(sync):
                    sync()
            return
        self._header_touched = True
        self._set_start_enabled(False)
        if not self._start_hidden_by_cap:
            self._start_hidden_by_cap = True
            self._start_visible_before_cap = self._start_visible()
        self._set_start_visible(False)
        try:
            if self.banner.mode == "cap":
                header.sync_emphasis(secondary=True)
        except RuntimeError:
            return

    def _set_start_enabled(self, enabled: bool) -> None:
        bench = self.workbench
        button = getattr(bench, "start_button", None) if bench is not None else None
        if button is not None:
            try:
                button.setEnabled(bool(enabled))
            except RuntimeError:
                pass

    def _start_visible(self) -> bool:
        bench = self.workbench
        button = getattr(bench, "start_button", None) if bench is not None else None
        if button is None:
            return False
        try:
            return bool(button.isVisible())
        except RuntimeError:
            return False

    def _set_start_visible(self, visible: bool) -> None:
        bench = self.workbench
        button = getattr(bench, "start_button", None) if bench is not None else None
        if button is not None:
            try:
                button.setVisible(bool(visible))
            except RuntimeError:
                pass


def attach_workbench(window: Any, bench: QWidget) -> QWidget:
    """Install the shared usage-cap controller on a window's WorkbenchView."""
    controller = getattr(window, "_usage_cap_ui", None)
    if controller is None:
        controller = UsageCapUIController(window)
        try:
            window._usage_cap_ui = controller
            window.usage_cap_ui = controller
        except Exception:  # noqa: BLE001 - test doubles may refuse attributes
            pass
    controller.install_workbench(bench)
    return bench


ensure_workbench = attach_workbench

__all__ = [
    "UsageCapBanner",
    "UsageCapRaiseDialog",
    "UsageCapUIController",
    "attach_workbench",
    "cap_segments",
    "cap_snapshot",
    "cap_usage_parts",
    "ensure_workbench",
    "is_cap_stopped_runtime",
]
