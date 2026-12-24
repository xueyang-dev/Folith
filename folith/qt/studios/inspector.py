"""Live Desk Inspector drawer paired with the panoramic Living Editorial Studio."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QBoxLayout, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from folith import privacy_mode
from .. import i18n, icons, style
from .editorial_desk import Evidence, _Hairline, usage_line
from .portrait import portrait
from .scene import SeatState


class _Portrait(QWidget):
    role = ""
    action = "rest"

    def paintEvent(self, event):  # noqa: N802
        if self.role:
            pix = portrait(self.role, self.height(), self.devicePixelRatioF(), style.current_theme(),
                           action=self.action)
            with QPainter(self) as painter:
                painter.drawPixmap(QPointF((self.width() - pix.deviceIndependentSize().width()) / 2, 0), pix)


class _TitleLabel(QLabel):
    """Inspector title that shows either one full line or two complete lines."""

    def __init__(self) -> None:
        super().__init__()
        self._full_text = ""
        self._lines: tuple[str, ...] = ()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def fullText(self) -> str:  # noqa: N802 - Qt 命名
        return self._full_text

    def setText(self, value: str) -> None:  # noqa: N802 - Qt 命名
        text = str(value or "")
        self._full_text = text
        self._lines = ()
        self.setToolTip(text)
        self._render()

    def set_lines(self, lines: tuple[str, ...]) -> None:
        lines = tuple(lines)
        if lines == self._lines:
            return
        self._lines = lines
        self._render()

    def _render(self) -> None:
        text = "\n".join(self._lines) if self._lines else self._full_text
        super().setText(text)


def _wrap_title(text: str, metrics, room: int) -> tuple[str, ...]:
    """Split a title into at most two complete lines that each fit in ``room``."""
    if "\n" in text:
        return tuple(text.splitlines()[:2])
    words = text.split()
    best = None
    for index in range(1, len(words)):
        first = " ".join(words[:index])
        second = " ".join(words[index:])
        widths = (metrics.horizontalAdvance(first), metrics.horizontalAdvance(second))
        if max(widths) <= room and (best is None or max(widths) < best[0]):
            best = (max(widths), (first, second))
    if best is not None:
        return best[1]
    best = None
    for index in range(1, len(text)):
        first, second = text[:index].rstrip(), text[index:].lstrip()
        if not first or not second:
            continue
        widths = (metrics.horizontalAdvance(first), metrics.horizontalAdvance(second))
        if max(widths) <= room and (best is None or max(widths) < best[0]):
            best = (max(widths), (first, second))
    if best is not None:
        return best[1]
    return (text,)


class LiveInspector(style.Surface):
    """Right-hand live work inspector showing what the selected mascot is doing right now."""

    locateRequested = Signal(int)
    openPageRequested = Signal(str)
    openWorkbenchRequested = Signal()

    def __init__(self, bench) -> None:
        super().__init__(bench, elevation="flat")
        self.b = bench
        self._state: SeatState | None = None
        self.grid = QGridLayout(self)
        self.grid.setHorizontalSpacing(20)
        self.identity = QWidget()
        self.header = QGridLayout(self.identity)
        self.header.setContentsMargins(0, 0, 0, 0)
        self.header.setHorizontalSpacing(10)
        self.header.setVerticalSpacing(5)
        self.avatar = _Portrait()
        self.avatar.setFixedSize(52, 46)
        self.title = style.set_text_role(_TitleLabel(), "card-title")
        self.status_chip = style.Chip()
        self.status_chip.setMaximumWidth(158)
        self.scope = style.set_text_role(style.ElideLabel(), "label")
        self.connection = style.set_text_role(style.ElideLabel(), "meta")
        self._header_wrapped: bool | None = None
        self._apply_header_layout(False)
        self.identity.installEventFilter(self)
        self.rule = _Hairline(self)

        # Only the evidence scrolls. Navigation stays in reach at every text length.
        self.preview = Evidence(self)
        self.src_heading, self.src_body = self.preview.add_field()
        self.translation_heading, self.translation = self.preview.add_field(i18n.tr("当前译文"))
        self.tgt_heading, self.tgt_body = self.preview.add_field()
        self.event_heading, self.event_body = self.preview.add_field(i18n.tr("最近角色事件"))

        self.actions = QWidget()
        buttons = QVBoxLayout(self.actions)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        self.locate_btn = style.ElideButton()
        style.mark_primary(self.locate_btn)
        self.locate_btn.clicked.connect(self._on_locate)
        self.open_btn = style.ElideButton(i18n.tr("打开完整工作台"))
        style.set_button(self.open_btn)
        self.open_btn.setIcon(icons.icon("workbench"))
        self.open_btn.clicked.connect(self.openWorkbenchRequested.emit)
        for button in (self.locate_btn, self.open_btn):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            buttons.addWidget(button)

        self.footer = QWidget()
        self.foot_layout = QBoxLayout(QBoxLayout.Direction.TopToBottom, self.footer)
        self.foot_layout.setContentsMargins(0, 0, 0, 0)
        self.foot_layout.setSpacing(6)
        self.usage = style.set_text_role(style.ElideLabel(), "label")
        self.privacy = style.set_text_role(style.ElideLabel(), "meta")
        self.audit = style.set_text_role(style.ElideLabel(), "meta")
        for glyph, lbl in (("pulse", self.usage), ("shield", self.privacy), ("file", self.audit)):
            line = QHBoxLayout()
            self.foot_layout.addLayout(line, 1)
            line.setSpacing(7)
            line.addWidget(icons.IconLabel(glyph, 15))
            line.addWidget(lbl, 1)
        for lbl in (self.scope, self.connection, self.usage, self.privacy, self.audit):
            lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.set_narrow(False)
        self.b.privacy_badge.installEventFilter(self)

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.identity and event.type() == QEvent.Type.Resize:
            self._fit_header()
        if obj is self.b.privacy_badge and event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self.sync_footer()
        return super().eventFilter(obj, event)

    def set_narrow(self, narrow: bool) -> None:
        self.preview.arrange(narrow)
        grid = self.grid
        for widget in (self.identity, self.rule, self.preview, self.actions, self.footer):
            grid.removeWidget(widget)
        self.foot_layout.setDirection(QBoxLayout.Direction.LeftToRight if narrow
                                      else QBoxLayout.Direction.TopToBottom)
        grid.setContentsMargins(18, 12 if narrow else 20, 18, 12 if narrow else 18)
        grid.setVerticalSpacing(8 if narrow else 16)
        grid.setRowStretch(0, int(narrow))
        grid.setRowStretch(2, int(not narrow))
        grid.setColumnStretch(0, 4 if narrow else 1)
        grid.setColumnStretch(1, 4 if narrow else 0)
        grid.setColumnStretch(2, 2 if narrow else 0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed if narrow
                           else QSizePolicy.Policy.Expanding)
        self.setMinimumWidth(0 if narrow else 312)
        self.setMaximumWidth(16777215 if narrow else 328)
        self.setMinimumHeight(178 if narrow else 0)
        self.setMaximumHeight(178 if narrow else 16777215)
        if narrow:
            grid.addWidget(self.identity, 0, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(self.preview, 0, 1)
            grid.addWidget(self.actions, 0, 2, Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(self.rule, 1, 0, 1, 3)
            grid.addWidget(self.footer, 2, 0, 1, 3)
        else:
            for row, widget in enumerate((self.identity, self.rule, self.preview, self.actions, self.footer)):
                grid.addWidget(widget, row, 0)

    def _apply_header_layout(self, wrapped: bool) -> None:
        if self._header_wrapped == wrapped:
            return
        self._header_wrapped = wrapped
        for widget in (self.avatar, self.title, self.status_chip,
                       self.connection, self.scope):
            self.header.removeWidget(widget)
        if wrapped:
            self.header.addWidget(self.avatar, 0, 0, 2, 1)
            self.header.addWidget(self.title, 0, 1, 1, 2)
            self.header.addWidget(self.status_chip, 1, 1, 1, 2,
                                  Qt.AlignmentFlag.AlignLeft)
            self.header.addWidget(self.connection, 2, 1, 1, 2)
            self.header.addWidget(self.scope, 3, 0, 1, 3)
        else:
            self.header.addWidget(self.avatar, 0, 0, 2, 1)
            self.header.addWidget(self.title, 0, 1)
            self.header.addWidget(self.status_chip, 0, 2)
            self.header.addWidget(self.connection, 1, 1, 1, 2)
            self.header.addWidget(self.scope, 2, 0, 1, 3)
        self.header.setColumnStretch(1, 1)

    def _fit_header(self) -> None:
        inner = self.identity.width()
        if inner <= 0:
            return
        gap = self.header.horizontalSpacing()
        avatar = self.avatar.width() or self.avatar.sizeHint().width()
        chip = min(self.status_chip.maximumWidth(),
                   self.status_chip.sizeHint().width())
        single_room = inner - avatar - 2 * gap - chip
        metrics = self.title.fontMetrics()
        text_room = metrics.horizontalAdvance(self.title.fullText())
        # Keep the same 80% comfort margin the narrow layout tests require so
        # a slightly wider Linux fallback font still fits without eliding.
        required = int(text_room / 0.80) + 1
        wrapped = single_room < required
        self._apply_header_layout(wrapped)
        if not wrapped:
            self.title.set_lines(())
            return
        title_room = inner - avatar - gap
        if title_room <= 0 or text_room / title_room <= 0.80:
            self.title.set_lines(())
            return
        self.title.set_lines(_wrap_title(self.title.fullText(), metrics, title_room))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._fit_header()

    def show_seat(self, state: SeatState | None) -> None:
        if state == self._state and state is not None:
            self.sync_footer()
            return
        if not state or not self._state or state.seat_id != self._state.seat_id or (
            state.segment_index != self._state.segment_index
        ):
            self.preview.verticalScrollBar().setValue(0)
        self._state = state
        self.avatar.role = state.role if state else ""
        self.avatar.action = "rest" if state and state.activity == "idle" else "work"
        self.avatar.update()
        has_translation = bool(state and state.translation)
        self.translation_heading.setVisible(has_translation)
        self.translation.setVisible(has_translation)
        self.translation.setText(state.translation if state else "")
        has_event = bool(state and state.event_basis)
        self.event_heading.setVisible(has_event)
        self.event_body.setVisible(has_event)
        self.event_body.setText(state.event_basis if has_event else "")
        if state and state.review_id:
            self.open_btn.setText(i18n.tr("进入审校"))
            self.open_btn.setIcon(icons.icon("review"))
        else:
            self.open_btn.setText(i18n.tr("打开完整工作台"))
            self.open_btn.setIcon(icons.icon("workbench"))
        if state is None:
            self.title.setText("—")
            self.status_chip.setText("—")
            self.status_chip.set_tone("muted")
            self.scope.setText("—")
            self.connection.setText("")
            self.src_heading.setText(i18n.tr("当前内容"))
            self.tgt_heading.setText(i18n.tr("当前状态"))
            self.src_body.setText("—")
            self.tgt_body.setText("—")
            self.event_body.setText("")
            self.locate_btn.setVisible(False)
            self.open_btn.setVisible(True)
            self._fit_header()
            self.sync_footer()
            return

        self.title.setText(state.title)
        chip_tone = {
            "done": "ok",
            "active": "info",
            "attention": "warn",
            "error": "danger",
        }.get(state.tone, "muted")
        chip_text = state.progress_text or (
            i18n.tr("工作中") if state.activity == "working"
            else i18n.tr("待处理") if state.activity == "needs_chief"
            else i18n.tr("待机")
        )
        self.status_chip.setText(chip_text)
        self.status_chip.setToolTip(chip_text)
        if self.status_chip.property("tone") != chip_tone:
            self.status_chip.set_tone(chip_tone)
        self._fit_header()

        self.scope.setText(state.scope or "—")
        self.connection.setText(state.connection)
        self.connection.setVisible(bool(state.connection))
        self.src_heading.setText(state.source_heading or i18n.tr("当前内容"))
        self.tgt_heading.setText(state.target_heading or i18n.tr("当前状态"))
        self.src_body.setText(state.sample_source or "—")
        self.tgt_body.setText(state.sample_target or "—")

        cta = state.primary_cta or (
            i18n.tr("在工作台定位此段") if state.segment_index is not None
            else i18n.tr("打开完整工作台")
        )
        self.locate_btn.setText(cta)
        self.locate_btn.setAccessibleName(cta)
        self.locate_btn.setVisible(True)
        # Keep a single clear workbench entry when the primary CTA already opens translation workbench.
        self.open_btn.setVisible(state.role != "translate")
        self.sync_footer()

    def sync_footer(self) -> None:
        b = self.b
        self.usage.setText("—" if b._projections_loading else usage_line(b._state))
        self.privacy.setText(
            i18n.tr("隐私模式开启中") if privacy_mode.is_enabled() else i18n.tr("隐私模式已关闭")
        )
        verified = not b._projections_loading and privacy_mode.evaluate_job_fully_local(b._state)
        self.audit.setText(i18n.tr("本任务全程本机") if verified else i18n.tr("本机核验 · —"))

    def _on_locate(self) -> None:
        if self._state is None:
            self.openWorkbenchRequested.emit()
            return
        if self._state.segment_index is not None:
            self.locateRequested.emit(self._state.segment_index)
        elif self._state.target_page:
            self.openPageRequested.emit(self._state.target_page)
        else:
            self.openWorkbenchRequested.emit()
