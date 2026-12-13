"""Read-only decisions and evidence. Mutations go through existing workbench controls."""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QGridLayout, QPushButton, QSizePolicy

from folith import privacy_mode, task_usage
from .. import i18n, style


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
        return i18n.tr("已冻结"), i18n.tr("查看交付"), "deliver"
    if blocking or preview.get("blocking") or preview.get("issues"):
        if blocking or b._state.get("p2_done"):
            return i18n.tr("有阻断项"), i18n.tr("处理阻断"), "fix"
    if preview.get("can_deliver") and b.deliver_button.isEnabled():
        return i18n.tr("可以交付"), i18n.tr("冻结交付"), "freeze"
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
            widget = style.set_text_role(style.ElideLabel(), role)
            widget.setTextFormat(Qt.TextFormat.PlainText)
            return widget

        self.heading = label("label")
        self.heading.setText(i18n.tr("总编桌"))
        self.title = label("card-title")
        self.primary = style.ElideButton("")
        style.mark_primary(self.primary)
        self.primary.setMinimumHeight(34)
        self.primary.clicked.connect(self.run)
        self.chapter = label("section")
        self.local = QPushButton()
        self.local.clicked.connect(self.local_issue)
        self.context = label("body")
        self.reason = label("body")
        self.handoff = label("meta")
        self.handoff.hide()  # Reserved for a persisted RoleEvent with an artifact.
        self.review = QPushButton()
        self.review.clicked.connect(lambda: studio.visit("review"))
        self.gate = QPushButton()
        self.gate.clicked.connect(lambda: self.navigate("fix"))
        for button in (self.local, self.review, self.gate):
            style.set_button(button, "plain", small=True)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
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
        widgets = (self.heading, self.title, self.primary, self.chapter, self.local, self.context,
                   self.handoff, self.review, self.gate, self.usage, self.privacy, self.audit)
        for widget in widgets:
            self.grid.removeWidget(widget)
        self.grid.setContentsMargins(16, 8 if narrow else 16, 16, 8 if narrow else 16)
        self.grid.setVerticalSpacing(4 if narrow else 12)
        self.grid.removeWidget(self.reason)
        self.grid.setRowStretch(10, 0 if narrow else 1)
        self.grid.addWidget(self.reason, 3 if narrow else 6, 1 if narrow else 0, 1, 2 if narrow else 1)
        self.setMinimumWidth(0 if narrow else 296)
        self.setMaximumWidth(16777215 if narrow else 304)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum if narrow
                           else QSizePolicy.Policy.Expanding)
        if narrow:
            for index, widget in enumerate(widgets):
                self.grid.addWidget(widget, index % 3, index // 3)
        else:
            for index, widget in enumerate(widgets):
                self.grid.addWidget(widget, index + int(index >= 6) + int(index >= 9), 0)

    def refresh(self, must, blocking):
        self.must, self.blocking = must, blocking
        self.sync_decision()
        self.sync_evidence(must, blocking)

    def sync_decision(self):
        b = self.b
        title, text, self.action = decision(b, self.must, self.blocking)
        self.title.setText(title)
        if self.action == "review" and b.current_page_id() == "review" and self.studio.edit.isEnabled():
            text, self.action = i18n.tr("编辑当前段"), "edit"
        self.primary.setText(text)
        self.primary.setAccessibleName(text)
        self.primary.setVisible(bool(text))

    def sync_evidence(self, must, blocking):
        b = self.b
        for button, count, template in (
            (self.review, must, "全书待核 {n}"), (self.gate, blocking, "全书阻断 {n}")):
            button.setText(i18n.tr(template, n=count if count is not None else "—"))
            button.setEnabled(count is not None)
        self.usage.setText("—" if b._projections_loading else usage_line(b._state))
        self.sync_privacy()
        verified = not b._projections_loading and privacy_mode.evaluate_job_fully_local(b._state)
        self.audit.setText(i18n.tr("本任务全程本机") if verified else i18n.tr("本机核验 · —"))

    def focus_chapter(self, chapter, issue, context, reason=""):
        self.issue = issue
        self.chapter.setText(chapter.title if chapter else "—")
        self.context.setText(context)
        self.reason.setText(reason)
        self.reason.setVisible(bool(reason))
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
