"""Opt-in Studio navigation. All commands and task data stay with WorkbenchView."""
from PySide6.QtGui import QLinearGradient, QPainter
from PySide6.QtWidgets import QHBoxLayout, QMenu, QPushButton, QSizePolicy, QWidget

from .. import adapter, components, i18n, stage, style, theme
from .member import Member


class StudioDesk(QWidget):
    def __init__(self, bench):
        super().__init__(bench)
        self.bench = bench
        self.enabled = False
        self._initial = False
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.members = {}
        self.summary = QPushButton(self)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.menu = QMenu(self.summary)
        self.summary.setMenu(self.menu)
        components.enable_menu_enter(self.summary)
        self.summary.hide()
        self.actions = {}
        for role, template in (("details", "主编 · {status}"), ("terms", "术语 · {status}"),
                               ("translate", "译员 · {status}"), ("review", "审校 · {status}"),
                               ("deliver", "交付 · {status}")):
            member = Member(role, template, self)
            member.present("—")
            self.members[role] = member
            row.addWidget(member, 1)
            member.clicked.connect(lambda checked=False, key=role: self.visit(key))
            action = self.menu.addAction(member.text())
            action.setCheckable(True)
            action.triggered.connect(member.click)
            self.actions[role] = action
        row.addWidget(self.summary)
        self.edit = QPushButton(i18n.tr("编辑当前段"))
        style.set_button(self.edit, "secondary", small=True)
        self.edit.clicked.connect(self.edit_current)
        bench.stage_bar.layout().insertWidget(1, self.edit)
        bench.details_popover.closed.connect(self.sync_selection)
        bench.review_panel.selectionChanged.connect(self.sync_edit)
        bench.tabs.currentChanged.connect(self.sync_edit)
        bench.segment_list.selectionModel().currentRowChanged.connect(self.sync_edit)
        previous = bench.details_button
        for button in (*self.members.values(), self.summary, bench.search_edit):
            QWidget.setTabOrder(previous, button)
            previous = button

    def open_task(self, enabled):
        self.enabled = self._initial = enabled
        self.bench.stage_bar.track.setVisible(not enabled)
        self.edit.setVisible(enabled)
        self.edit.setEnabled(False)
        self.setVisible(enabled)

    def visit(self, role):
        b = self.bench
        self._initial = False
        if not b.flush_draft():
            self.sync_selection()
            b.focus_editor()
            return
        if role == "translate" and b.terms_open():
            b._set_left_panel("terms", False, remember=False)
        if role == "terms":
            b._set_left_panel("terms", True, remember=False)
        elif role == "details" and not b.task_started():
            b.show_page("translate")
        else:
            b.show_page(role)
        self.sync_selection()

    def sync_edit(self):
        if not self.enabled:
            return
        b = self.bench
        if b._projections_loading or not b.task_started():
            self.edit.setEnabled(False)
            return
        if b.current_page_id() == "review":
            index = b.review_panel.selected_item().get("segment_index")
            row = b._rows_by_index.get(index)
        else:
            position = b.segment_list.currentIndex().row()
            row = b._rows[position] if 0 <= position < len(b._rows) else None
        self.edit.setEnabled(row is not None and not row.excluded
                             and not adapter.segment_is_readonly(b._state, row.index))

    def edit_current(self):
        b = self.bench
        if not b.flush_draft():
            b.focus_editor()
            return
        self._initial = False
        if b.current_page_id() == "review":
            b.review_panel.edit_button.click()
        elif b.current_index() >= 0:
            b.show_segment_for_edit(b.current_index())

    def sync_selection(self):
        if not self.enabled:
            return
        b = self.bench
        page = b.current_page_id()
        if b.details_popover.isVisible() or not b.task_started():
            page = "details"
        elif page == "translate" and b.terms_open():
            page = "terms"
        elif page in ("report", "cases", "qa"):
            page = "deliver"
        for role, button in self.members.items():
            button.setChecked(role == page)
            self.actions[role].setChecked(role == page)
        self._fit()

    def refresh(self, view, blocking):
        if not self.enabled:
            return
        b = self.bench
        started = b.task_started()
        loading = b._projections_loading
        steps = {item["id"]: item for item in view["steps"]}
        review = b.review_panel.view() if not loading else {}
        must = (review.get("group_counts") or {}).get("must")
        ready = started and not loading
        if self._initial or b.current_page_id() != "review":
            self.sync_edit()
        snapshot = b._delivery_preview.get("snapshot") or {}
        skipped = (review.get("readiness") or {}).get("status") == "not_required"
        for role, button in self.members.items():
            button.setEnabled(ready or (role == "details" and not started))
            if loading or not started:
                button.present("—" if loading else
                               i18n.tr("准备") if role == "details" else i18n.tr("未开始"))
            elif role == "details":
                button.present(i18n.tr("任务详情"), fraction=1)
            elif role == "terms":
                terms = b.terms_panel._view
                if b._terms_blocked:
                    button.present(i18n.tr("待确认 {v0}", v0=terms.get("pending_count", 0)),
                                   attention=True)
                else:
                    count = len(terms["rows"]) if terms.get("rows") is not None else "—"
                    button.present(str(count), fraction=float(bool(terms.get("frozen"))))
            elif role == "review" and must:
                button.present(i18n.tr("{count} 待核", count=must), attention=True)
            elif role == "review" and skipped:
                button.present(i18n.tr("未启用"))
            elif role == "deliver" and blocking and not snapshot.get("current"):
                button.present(i18n.tr("{count} 项阻断", count=blocking), attention=True)
            elif role == "deliver" and snapshot.get("diverged"):
                button.present(i18n.tr("当前稿已变更"), attention=True)
            else:
                item = steps[role]
                done = item["state"] == stage.DONE
                status = item["hint"] or (i18n.tr("已完成") if done else "—")
                if role == "deliver" and status == "—":
                    status = i18n.tr("待预检")
                button.present(status, attention=item["state"] == stage.ATTENTION,
                               fraction=1 if done else item.get("fraction", 0))
            if role == "review":
                reason = i18n.tr("当前任务未启用独立审校") if skipped else ""
                button.setAccessibleDescription(reason)
                button.setToolTip(reason or button.text())
            action = self.actions[role]
            action.setEnabled(button.isEnabled())
            if action.text() != button.text():
                action.setText(button.text())
        if self._initial and not loading:
            self._initial = False
            if (started and must and not b._terms_blocked and not b._pending_projection_page
                    and b.current_page_id() == "translate" and not b.has_uncommitted_editor_change()):
                b.show_page("review")

    def _fit(self):
        seat = self.width() // len(self.members)
        compact = any(button.fontMetrics().horizontalAdvance(button.text()) + 40 > seat
                      for button in self.members.values())
        for button in self.members.values():
            button.setVisible(not compact)
        self.summary.setVisible(compact)
        if compact:
            current = next((m for m in self.members.values() if m.isChecked()), self.members["translate"])
            review = self.members["review"]
            label = review.text() if review.attention else current.text()
            if self.summary.text() != label:
                self.summary.setText(label)
            height = 36
        elif self.width() <= 940:
            height = 76
        else:
            height = 112 if self.width() >= 1320 else 104
        if self.height() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._fit()

    def paintEvent(self, event):  # noqa: N802
        if not self.summary.isHidden():
            return
        tokens = theme.tokens(style.current_theme())
        p = QPainter(self)
        top = self.height() - 43
        wood = QLinearGradient(0, top, 0, self.height())
        warm = theme.qcolor(tokens["warning"])
        for stop, opacity in ((0, .12), (.23, .25), (.25, .32), (1, .18)):
            warm.setAlphaF(opacity)
            wood.setColorAt(stop, warm)
        p.fillRect(0, top, self.width(), 40, wood)
        p.fillRect(0, self.height() - 3, self.width(), 3, theme.qcolor(tokens["border-strong"]))
        p.end()
