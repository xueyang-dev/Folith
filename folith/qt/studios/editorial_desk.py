"""Read-only decisions and evidence. Mutations go through existing workbench controls."""

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QFrame, QGridLayout, QLabel, QScrollArea, QSizePolicy, QWidget

from folith import privacy_mode, task_usage
from .. import i18n, style, theme


class _Hairline(QWidget):
    """Theme-aware 1 px horizontal divider."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event):  # noqa: N802
        tokens = theme.tokens(style.current_theme())
        p = QPainter(self)
        p.fillRect(self.rect(), theme.qcolor(tokens["border-hairline"]))
        p.end()


class Evidence(QScrollArea):
    """Selectable source text and review notes with independently scrolling content."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.viewport().setAutoFillBackground(False)
        body = QWidget()
        self.setWidget(body)
        body.setAutoFillBackground(False)
        self.content = QGridLayout(body)
        self.content.setContentsMargins(0, 0, 8, 0)
        self.content.setVerticalSpacing(6)
        self.fields = []

    def add_field(self, title=""):
        heading = style.set_text_role(QLabel(title), "label")
        body = style.set_text_role(QLabel(), "body")
        body.setTextFormat(Qt.TextFormat.PlainText)
        body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                     Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.fields.append((heading, body))
        return heading, body

    def arrange(self, narrow):
        content = self.content
        content.setColumnStretch(0, int(not narrow))
        content.setColumnStretch(1, int(narrow))
        content.setHorizontalSpacing(12 if narrow else 0)
        for index, (heading, body) in enumerate(self.fields):
            content.removeWidget(heading)
            content.removeWidget(body)
            heading.setContentsMargins(0, 8 if index and not narrow else 0, 0, 0)
            content.addWidget(heading, 2 * index, 0, Qt.AlignmentFlag.AlignTop)
            content.addWidget(body, 2 * index + int(not narrow), int(narrow))
        content.setRowStretch(len(self.fields) * 2, 1)


class _DeskLink(QAbstractButton):
    """Left-aligned (RTL-mirrored) interactive row with a subtle trailing chevron."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_SIZES["label"])
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)

    def setText(self, text):  # noqa: N802
        super().setText(text)
        self.setAccessibleName(text)
        self.setToolTip(text)
        self.update()

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def enterEvent(self, event):  # noqa: N802
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event):  # noqa: N802
        tokens = theme.tokens(style.current_theme())

        def color(key):
            return theme.qcolor(tokens[key])

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        enabled = self.isEnabled()
        hovered = enabled and self.underMouse()
        if enabled and self.isDown():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color("bg-selected"))
            p.drawRoundedRect(rect, 6, 6)
        elif hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color("bg-hover"))
            p.drawRoundedRect(rect, 6, 6)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color("accent"), 1.5))
            p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        rtl = self.isRightToLeft()
        pad_lead = 6 if hovered or self.hasFocus() else 0
        chevron_space = 18
        text_rect = QRectF(
            rect.left() + (chevron_space if rtl else pad_lead),
            rect.top(),
            max(0.0, rect.width() - pad_lead - chevron_space),
            rect.height(),
        )
        ink = color("accent-hover" if hovered else "accent" if enabled else "disabled-ink")
        p.setPen(ink)
        elided = self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideRight, int(text_rect.width()))
        align = (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter
        p.drawText(text_rect, align, elided)
        if enabled and self.text() and self.text() != "—":
            cx = rect.left() + 8 if rtl else rect.right() - 8
            cy = rect.center().y()
            dx = -3 if rtl else 3
            p.setPen(QPen(color("accent" if hovered else "text-muted"), 1.4,
                          Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawLine(QPointF(cx - dx, cy - 3.5), QPointF(cx, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx - dx, cy + 3.5))
        p.end()


def usage_line(state):
    ledger = state.get("llm_usage") or {}
    usage = task_usage.usage_view(ledger)
    unknown = i18n.tr("未上报")
    tokens = unknown
    if usage["available"] and ledger.get("total_tokens") is not None:
        tokens = str(usage["total_tokens"])
        if usage["estimated_calls"]:
            tokens = i18n.tr("约 {n}（部分未上报）", n=tokens) if usage["total_tokens"] else unknown
    return i18n.tr("调用 {n} · Token {t}", n=usage["calls"] if usage["available"] else unknown,
                   t=tokens)


def decision(b, must, blocking):
    if b._projections_loading:
        return "—", "", ""
    if b._terms_blocked:
        return i18n.tr("待确认术语"), i18n.tr("处理术语"), "terms"
    if not b.start_button.isHidden():
        return b.start_button.text(), b.start_button.text(), "resume"
    if must:
        return i18n.tr("必须处理 {v0}", v0=must), i18n.tr("进入审校"), "review"
    preview = b._delivery_preview
    snapshot = preview.get("snapshot") or {}
    if snapshot.get("current"):
        return i18n.tr("已交付"), i18n.tr("查看交付"), "deliver"
    if blocking or preview.get("blocking") or preview.get("issues"):
        if blocking or b._state.get("p2_done"):
            return i18n.tr("有阻断项"), i18n.tr("处理阻断"), "fix"
    if preview.get("can_deliver") and b.deliver_button.isEnabled():
        return i18n.tr("可以交付"), i18n.tr("生成交付"), "freeze"
    status = b._last_runtime.get("status")
    if status in ("failed", "cancelled", "interrupted", "stalled", "paused"):
        return i18n.tr_dynamic(b._last_runtime.get("headline") or i18n.tr("运行记录")), i18n.tr("运行记录"), "activity"
    if b._state.get("p2_done"):
        return i18n.tr("待预检"), i18n.tr("查看交付"), "deliver"
    if b._all_rows:
        return i18n.tr("译文"), i18n.tr("查看当前段"), "translate"
    return i18n.tr("运行记录"), i18n.tr("运行记录"), "activity"


class EditorialDesk(style.Surface):
    def __init__(self, studio):
        super().__init__(studio.bench, elevation="flat")
        self.studio = studio
        self.b = studio.bench
        self.grid = QGridLayout(self)
        self.grid.setSpacing(8)
        self.grid.setContentsMargins(16, 16, 16, 16)

        def label(role):
            widget = style.set_text_role(style.ElideLabel(parent=self), role)
            widget.setTextFormat(Qt.TextFormat.PlainText)
            return widget

        self.heading = label("label")
        self.heading.setText(i18n.tr("总编桌"))
        self.title = label("card-title")
        self.primary = style.ElideButton("")
        style.mark_primary(self.primary)
        self.primary.setMinimumHeight(34)
        self.primary.clicked.connect(self.run)
        self.top_rule = _Hairline(self)
        self.chapter = label("section")
        self.local = _DeskLink(self)
        self.local.clicked.connect(self.local_issue)
        self.context = label("body")
        self.reason = label("body")
        self.preview = Evidence(self)
        _, self.source_text = self.preview.add_field(i18n.tr("原文"))
        self.note_heading, self.note_text = self.preview.add_field(i18n.tr("审校说明"))
        self.preview.arrange(False)
        self.handoff = label("meta")
        self.handoff.hide()  # Reserved for a persisted RoleEvent with an artifact.
        self.review = _DeskLink(self)
        self.review.clicked.connect(lambda: studio.visit("review"))
        self.gate = _DeskLink(self)
        self.gate.clicked.connect(lambda: self.navigate("fix"))
        self.footer_rule = _Hairline(self)
        self.usage = label("meta")
        self.privacy = label("meta")
        self.audit = label("meta")
        self.narrow = None
        self.action = ""
        self.must = self.blocking = None
        self.issue = None
        self.arrange(False)
        self.b.privacy_badge.installEventFilter(self)

    def eventFilter(self, obj, event):  # noqa: N802
        # The window updates the badge even when the job is idle.
        if obj is self.b.privacy_badge and event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self.sync_privacy()
        return super().eventFilter(obj, event)

    def sync_privacy(self):
        self.privacy.setText(i18n.tr("隐私模式开启中") if privacy_mode.is_enabled()
                             else i18n.tr("隐私模式已关闭"))

    def arrange(self, narrow):
        if self.narrow == narrow:
            return
        self.narrow = narrow
        all_widgets = (
            self.heading, self.title, self.primary, self.top_rule, self.chapter, self.local,
            self.context, self.reason, self.preview, self.handoff, self.review, self.gate, self.footer_rule,
            self.usage, self.privacy, self.audit,
        )
        for widget in all_widgets:
            self.grid.removeWidget(widget)
        self.grid.setContentsMargins(16, 10 if narrow else 16, 16, 10 if narrow else 16)
        self.grid.setHorizontalSpacing(16 if narrow else 8)
        self.grid.setVerticalSpacing(4 if narrow else 10)
        for col in range(4):
            self.grid.setColumnStretch(col, 0)
        self.grid.setRowStretch(6, 0 if narrow else 1)
        self.context.setVisible(narrow)
        self.reason.setVisible(narrow and bool(self.reason.fullText()))
        self.preview.setVisible(not narrow)
        self.top_rule.setVisible(not narrow)
        self.footer_rule.setVisible(not narrow)
        self.setMinimumWidth(0 if narrow else 296)
        self.setMaximumWidth(16777215 if narrow else 304)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum if narrow
                           else QSizePolicy.Policy.Expanding)
        if narrow:
            for col, stretch in ((0, 2), (1, 3), (2, 2), (3, 2)):
                self.grid.setColumnStretch(col, stretch)
            narrow_slots = (
                (self.heading, 0, 0), (self.title, 1, 0), (self.primary, 2, 0),
                (self.chapter, 0, 1), (self.local, 1, 1), (self.context, 2, 1),
                (self.review, 0, 2), (self.gate, 1, 2), (self.handoff, 2, 2),
                (self.usage, 0, 3), (self.privacy, 1, 3), (self.audit, 2, 3),
            )
            for widget, row, col in narrow_slots:
                self.grid.addWidget(widget, row, col)
            self.grid.addWidget(self.reason, 3, 1, 1, 2)
        else:
            self.grid.setColumnStretch(0, 1)
            wide_rows = (
                (0, self.heading), (1, self.title), (2, self.primary), (3, self.top_rule),
                (4, self.chapter), (5, self.local), (6, self.preview),
                (8, self.handoff), (9, self.review), (10, self.gate),
                (12, self.footer_rule), (13, self.usage), (14, self.privacy), (15, self.audit),
            )
            for row, widget in wide_rows:
                self.grid.addWidget(widget, row, 0)

    def refresh(self, must, blocking):
        self.must, self.blocking = must, blocking
        self.sync_decision()
        self.sync_evidence(must, blocking)

    def sync_decision(self):
        b = self.b
        title, text, self.action = decision(b, self.must, self.blocking)
        self.title.setText(title)
        page = b.current_page_id()
        # Avoid duplicate primary buttons when already inside the target action page.
        if self.action == "review" and page == "review":
            text, self.action = "", ""
        elif self.action in ("freeze", "deliver") and page == "deliver":
            text, self.action = "", ""
        self.primary.setText(text)
        self.primary.setAccessibleName(text)
        self.primary.setVisible(bool(text))

    def sync_evidence(self, must, blocking):
        b = self.b
        multi = self.studio.chapters.model().rowCount() > 1
        for button, count, template in (
            (self.review, must, "全书待核 {n}"), (self.gate, blocking, "全书阻断 {n}")):
            if button is self.review and count and b.review_panel.pending_segments:
                button.setText(b.review_panel.pending_label(count))
            else:
                button.setText(i18n.tr(template, n=count if count is not None else "—"))
            button.setEnabled(count is not None)
            # In single-chapter books, chapter-level counts already equal book-level counts.
            button.setVisible(multi)
        self.usage.setText("—" if b._projections_loading else usage_line(b._state))
        self.sync_privacy()
        verified = not b._projections_loading and privacy_mode.evaluate_job_fully_local(b._state)
        self.audit.setText(i18n.tr("本任务全程本机") if verified else i18n.tr("本机核验 · —"))

    def focus_chapter(self, chapter, issue, context, reason=""):
        self.issue = issue
        self.chapter.setText(chapter.title if chapter else "—")
        self.context.setText(context)
        self.reason.setText(reason)
        self.reason.setVisible(self.narrow and bool(reason))
        if self.source_text.text() != context or self.note_text.text() != reason:
            self.preview.verticalScrollBar().setValue(0)
            self.source_text.setText(context)
            self.note_text.setText(reason)
            self.note_heading.setVisible(bool(reason))
            self.note_text.setVisible(bool(reason))
        self.local.setEnabled(issue is not None)
        self.local.setText(i18n.tr("本章待核 {a} · 阻断 {b}", a=chapter.pending,
                                   b=chapter.counts[3]) if chapter else "—")

    def local_issue(self):
        if self.issue is not None:
            self.studio.locate(self.issue)

    def run(self):
        self.navigate(self.action)

    def navigate(self, action):
        b = self.b
        if not b.flush_draft():
            b.focus_editor()
            return
        if action == "edit":
            self.studio.edit_current()
        elif action == "freeze":
            if b._delivery_preview.get("can_deliver"):
                b.deliver_button.click()
        elif action == "resume":
            b.start_button.click()
        elif action == "fix":
            first = next(iter(b.blocking_items()), {})
            if isinstance(first.get("segment_index"), int):
                self.studio.locate(first["segment_index"])
            else:
                self.studio.visit("deliver")
        elif action == "translate":
            self.studio.locate(max(0, b.current_index()))
        elif action:
            self.studio.visit(action)
