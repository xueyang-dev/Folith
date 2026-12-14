"""Live Desk Inspector drawer paired with the panoramic Living Editorial Studio."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from folith import privacy_mode
from .. import i18n, style
from .editorial_desk import _Hairline, usage_line
from .scene import SeatState


class LiveInspector(style.Surface):
    """Right-hand live work inspector showing what the selected mascot is doing right now."""

    locateRequested = Signal(int)
    openPageRequested = Signal(str)
    openWorkbenchRequested = Signal()

    def __init__(self, bench) -> None:
        super().__init__(bench, elevation="flat")
        self.b = bench
        self._state: SeatState | None = None
        self.setMinimumWidth(296)
        self.setMaximumWidth(340)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        # Header: role title + live status chip
        top = QHBoxLayout()
        top.setSpacing(8)
        self.title = style.set_text_role(style.ElideLabel(), "card-title")
        self.status_chip = style.Chip("", tone="muted")
        top.addWidget(self.title, 1)
        top.addWidget(self.status_chip, 0)
        root.addLayout(top)

        self.scope = style.set_text_role(style.ElideLabel(), "label")
        self.connection = style.set_text_role(style.ElideLabel(), "meta")
        for lbl in (self.scope, self.connection):
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            root.addWidget(lbl)

        root.addWidget(_Hairline(self))

        # Live work detail card with role-accurate headings & state-driven Primary CTA
        self.preview_card = style.Surface(self, elevation="flat", fill="bg-surface-subtle")
        self.preview_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        card_lay = QVBoxLayout(self.preview_card)
        card_lay.setContentsMargins(12, 12, 12, 12)
        card_lay.setSpacing(8)

        self.src_heading = style.set_text_role(QLabel(i18n.tr("当前内容")), "label")
        self.src_body = style.set_text_role(QLabel("—"), "body")
        self.src_body.setWordWrap(True)
        self.src_body.setTextFormat(Qt.TextFormat.PlainText)

        self.tgt_heading = style.set_text_role(QLabel(i18n.tr("当前状态")), "label")
        self.tgt_body = style.set_text_role(QLabel("—"), "body")
        self.tgt_body.setWordWrap(True)
        self.tgt_body.setTextFormat(Qt.TextFormat.PlainText)

        # State-driven Primary CTA (e.g. 处理第 6 段 / 确认术语 / 查看实时译文 / 前往冻结交付)
        self.locate_btn = style.ElideButton(i18n.tr("打开完整工作台"))
        style.mark_primary(self.locate_btn)
        self.locate_btn.setMinimumHeight(34)
        self.locate_btn.clicked.connect(self._on_locate)

        for w in (self.src_heading, self.src_body, self.tgt_heading, self.tgt_body, self.locate_btn):
            card_lay.addWidget(w)
        root.addWidget(self.preview_card)

        root.addStretch(1)

        # Bottom verifiable usage + privacy + secondary workbench entry
        root.addWidget(_Hairline(self))
        self.usage = style.set_text_role(style.ElideLabel("—"), "label")
        self.privacy = style.set_text_role(style.ElideLabel(""), "meta")
        self.audit = style.set_text_role(style.ElideLabel(""), "meta")
        for lbl in (self.usage, self.privacy, self.audit):
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            root.addWidget(lbl)

        self.open_btn = QPushButton(i18n.tr("打开完整工作台"))
        style.set_button(self.open_btn, "secondary", small=True)
        self.open_btn.setMinimumHeight(32)
        self.open_btn.clicked.connect(self.openWorkbenchRequested.emit)
        root.addWidget(self.open_btn)

        self.b.privacy_badge.installEventFilter(self)

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.b.privacy_badge and event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self.sync_footer()
        return super().eventFilter(obj, event)

    def set_narrow(self, narrow: bool) -> None:
        self.setMinimumWidth(0 if narrow else 296)
        self.setMaximumWidth(16777215 if narrow else 340)
        self.setMinimumHeight(256 if narrow else 0)
        self.preview_card.setMinimumHeight(112 if narrow else 0)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding if narrow else QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Minimum if narrow else QSizePolicy.Policy.Expanding,
        )

    def show_seat(self, state: SeatState | None) -> None:
        self._state = state
        if state is None:
            self.title.setText("—")
            self.status_chip.setText("—")
            self.scope.setText("—")
            self.connection.setText("")
            self.src_heading.setText(i18n.tr("当前内容"))
            self.tgt_heading.setText(i18n.tr("当前状态"))
            self.src_body.setText("—")
            self.tgt_body.setText("—")
            self.locate_btn.setVisible(False)
            self.open_btn.setVisible(True)
            self.sync_footer()
            return

        self.title.setText(state.title)
        chip_tone = {
            "done": "success",
            "active": "accent",
            "attention": "warning",
            "error": "danger",
        }.get(state.tone, "muted")
        chip_text = state.progress_text or (
            i18n.tr("工作中") if state.activity == "working"
            else i18n.tr("待处理") if state.activity == "needs_chief"
            else i18n.tr("待机")
        )
        self.status_chip.setText(chip_text)
        self.status_chip.setProperty("tone", chip_tone)
        style.repolish(self.status_chip)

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
