"""Opt-in Studio navigation. All commands and task data stay with WorkbenchView."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QLinearGradient, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from .. import adapter, components, i18n, icons, stage, style, theme
from .member import Member
from .chapter_map import ChapterMap
from .editorial_desk import EditorialDesk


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
        header = bench.header_actions_bar.parentWidget().layout()
        header.insertWidget(header.indexOf(bench.header_actions_bar), self.edit)
        self.editorial = EditorialDesk(self)
        self.rail = style.Surface(bench, elevation="flat")
        self.rail.setFixedWidth(224)
        column = QVBoxLayout(self.rail)
        column.setContentsMargins(8, 8, 8, 8)
        top = QHBoxLayout()
        column.addLayout(top)
        top.addWidget(style.set_text_role(QLabel(i18n.tr("章节")), "section"), 1)
        collapse = QPushButton(i18n.tr("收起"))
        style.set_button(collapse, "plain", small=True)
        top.addWidget(collapse)
        self.chapters = ChapterMap()
        column.addWidget(self.chapters)
        bench.workspace_grid.addWidget(self.rail, 0, 0)
        self.combo = style.ComboBox()
        self.combo.setFixedWidth(144)
        self.combo.setAccessibleName(i18n.tr("章节"))
        self.combo.setModel(self.chapters.model())
        self.expand = QPushButton(i18n.tr("章节"))
        self.tools = QPushButton(i18n.tr("段落工具"))
        self.tools.setCheckable(True)
        header.insertWidget(header.indexOf(self.edit), self.tools)
        for widget in (self.expand, self.combo):
            bench.stage_bar.layout().insertWidget(1, widget)
        for widget in (self.expand, self.tools):
            style.set_button(widget, "secondary", small=True)
        collapse.clicked.connect(lambda: self.collapse(True))
        self.expand.clicked.connect(lambda: self.collapse(False))
        self.tools.toggled.connect(self.toggle_tools)
        self.chapters.clicked.connect(lambda idx: self.jump(idx.row()))
        self.chapters.enteredChapter.connect(self.jump)
        self.combo.activated.connect(self.jump)
        self.collapsed = False
        self.revision = None
        bench.segment_list.selectionModel().currentRowChanged.connect(self.follow)
        bench.review_panel.selectionChanged.connect(self.follow)
        bench.details_popover.closed.connect(self.sync_selection)
        bench.review_panel.selectionChanged.connect(self.sync_edit)
        bench.tabs.currentChanged.connect(self.sync_edit)
        bench.tabs.currentChanged.connect(self.follow)
        bench.segment_list.selectionModel().currentRowChanged.connect(self.sync_edit)
        self.filter = style.ComboBox()
        self.filter.setAccessibleName(i18n.tr("筛选"))
        self.filter.setFixedWidth(104)
        for i, (name, button) in enumerate(bench.status_buttons.items()):
            self.filter.addItem(button.text(), name)
            button.toggled.connect(lambda on, slot=i: on and self.filter.setCurrentIndex(slot))
        self.filter.activated.connect(lambda i: bench.set_status_filter(self.filter.itemData(i)))
        bench.toolbar_bar.layout().insertWidget(1, self.filter)
        previous = bench.details_button
        for button in (*self.members.values(), self.summary, self.chapters, bench.search_edit):
            QWidget.setTabOrder(previous, button)
            previous = button

    def open_task(self, enabled):
        self.enabled = self._initial = enabled
        self.bench.stage_bar.track.setVisible(not enabled)
        self.filter.setVisible(enabled)
        b = self.bench
        style.set_button(b.start_button, "secondary" if enabled else "primary")
        b.start_button.setIcon(icons.icon("play", 16, "text-secondary" if enabled else "text-on-accent"))
        b.tabs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored if enabled
                             else QSizePolicy.Policy.Preferred)
        b.status_segments.setVisible(not enabled)
        b.search_edit.setMinimumWidth(128 if enabled else 200)
        for button in (b.find_replace_button, b.concordance_button, b.terms_button,
                       b.outline_button, b.scope_button):
            if not button.toolTip():
                button.setToolTip(button.text())
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if enabled
                                      else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.edit.hide()
        self.revision = None
        self.tools.setChecked(False)
        self.arrange()
        self.bench._layout_translation_columns()
        self.edit.setEnabled(False)
        self.setVisible(enabled)

    def collapse(self, value):
        self.collapsed = value
        self.arrange()

    def toggle_tools(self, checked):
        self.tools.setText(i18n.tr("返回总编桌") if checked else i18n.tr("段落工具"))
        self.arrange()
        self.bench._layout_translation_columns()

    def arrange(self):
        b = self.bench
        active = self.enabled and b.task_started()
        translation = b.current_page_id() == "translate"
        width = b.window().width()
        narrow = width <= 980 or (not translation and width < 1240)
        tools = translation and self.tools.isChecked()
        self.tools.setVisible(active and translation and bool(b._all_rows))
        # Give the shared side panels room when the manuscript is already narrow.
        drawer = narrow or (not translation and width < 1400) or (translation and b.left_open()) or tools
        self.combo.setVisible(active and drawer)
        self.expand.setVisible(active and not drawer and self.collapsed)
        self.rail.setVisible(active and not drawer and not self.collapsed)
        if active and (self.editorial.narrow != narrow or b.workspace_grid.indexOf(self.editorial) < 0):
            grid = b.workspace_grid
            grid.removeWidget(self.editorial)
            grid.addWidget(self.editorial, 1 if narrow else 0, 1 if narrow else 2)
            self.editorial.arrange(narrow)
        self.editorial.setVisible(active and not tools)

    def jump(self, number):
        if number >= 0:
            self.locate(self.chapters.model().chapters[number].first)

    def locate(self, index):
        b = self.bench
        if not b.flush_draft():
            self.follow()
            b.focus_editor()
            return
        self._initial = False
        if b.terms_open():
            b._set_left_panel("terms", False, remember=False)
        b.show_segment_for_edit(index)
        self.follow()

    def follow(self):
        if not self.enabled:
            return
        b = self.bench
        model = self.chapters.model()
        index = b.current_index()
        if b.current_page_id() == "review":
            index = b.review_panel.selected_item().get("segment_index", index)
        elif b.segment_list.currentIndex().isValid():
            pos = b.segment_list.currentIndex().row()
            if pos < len(b._rows):
                index = b._rows[pos].index
        number = model.owner.get(index, -1)
        self.combo.setCurrentIndex(number)
        if number < 0:
            self.editorial.focus_chapter(None, None, "—")
            return
        idx = model.index(number)
        if self.chapters.currentIndex() != idx:
            self.chapters.setCurrentIndex(idx)
        chapter = model.chapters[number]
        focus = index if b.current_page_id() == "review" or chapter.issue is None else chapter.issue
        context = i18n.tr("第 {v0} 段", v0=focus + 1)
        row = b._rows_by_index.get(focus)
        if row:
            context += "  " + row.source_preview
        self.editorial.focus_chapter(chapter, chapter.issue, context, model.reasons.get(focus, ""))

    def patch(self, rows):
        self.chapters.model().patch(rows)
        self.follow()

    def rebuild(self):
        b = self.bench
        loading = b._projections_loading
        self.chapters.model().rebuild([] if loading else b._all_rows,
            b._outline_payload.get("outline") or {}, b._outline_mapping,
            b._review_items, [] if loading else b.blocking_items())
        self.follow()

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
            self.edit.hide()
            return
        if b.current_page_id() == "review":
            index = b.review_panel.selected_item().get("segment_index")
            row = b._rows_by_index.get(index)
        else:
            position = b.segment_list.currentIndex().row()
            row = b._rows[position] if 0 <= position < len(b._rows) else None
        self.edit.setEnabled(row is not None and not row.excluded
                             and not adapter.segment_is_readonly(b._state, row.index))

        self.edit.setVisible(self.edit.isEnabled() and (b.current_page_id() != "translate" or b.terms_open()))
        self.editorial.sync_decision()

    def edit_current(self):
        b = self.bench
        if not b.flush_draft():
            b.focus_editor()
            return
        self._initial = False
        if b.current_page_id() == "review":
            b.review_panel.edit_button.click()
        elif b.current_index() >= 0:
            self.locate(b.current_index())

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
        self.edit.setVisible(self.edit.isEnabled() and page not in ("translate", "details"))
        self.arrange()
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
        key = (b.job_id, loading, b._review_key, len(b._all_rows))
        if key != self.revision:
            self.revision = key
            self.rebuild()
        self.editorial.refresh(must, blocking)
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
                button.present(i18n.tr("任务详情"), tone="done", fraction=1)
            elif role == "terms":
                terms = b.terms_panel._view
                if b._terms_blocked:
                    button.present(i18n.tr("待确认 {v0}", v0=terms.get("pending_count", 0)),
                                   tone="attention")
                else:
                    count = len(terms["rows"]) if terms.get("rows") is not None else "—"
                    button.present(str(count), tone="done" if terms.get("frozen") else "idle", fraction=float(bool(terms.get("frozen"))))
            elif role == "review" and must:
                button.present(i18n.tr("{count} 待核", count=must), tone="attention")
            elif role == "review" and skipped:
                button.present(i18n.tr("未启用"))
            elif role == "deliver" and blocking and not snapshot.get("current"):
                button.present(i18n.tr("{count} 项阻断", count=blocking), tone="error")
            elif role == "deliver" and snapshot.get("diverged"):
                button.present(i18n.tr("当前稿已变更"), tone="attention")
            else:
                item = steps[role]
                done = item["state"] == stage.DONE
                status = item["hint"] or (i18n.tr("已完成") if done else "—")
                if role == "deliver" and status == "—":
                    status = i18n.tr("待预检")
                tone = {stage.DONE: "done", stage.CURRENT: "active",
                        stage.ATTENTION: "attention"}.get(item["state"], "idle")
                if role == "deliver" and item["state"] == stage.ATTENTION:
                    tone = "error"
                button.present(status, tone=tone,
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
        self.arrange()
        self._fit()

    def paintEvent(self, event):  # noqa: N802
        if not self.summary.isHidden():
            return
        tokens = theme.tokens(style.current_theme())
        p = QPainter(self)
        top = self.height() - 43
        wash = theme.qcolor(tokens["accent"])
        wash.setAlpha(9)
        p.fillRect(0, 0, self.width(), top, wash)
        p.fillRect(0, 0, self.width(), 1, theme.qcolor(tokens["border-hairline"]))
        wood = QLinearGradient(0, top, 0, self.height())
        warm = theme.qcolor(tokens["warning"])
        for stop, opacity in ((0, .12), (.23, .25), (.25, .32), (1, .18)):
            warm.setAlphaF(opacity)
            wood.setColorAt(stop, warm)
        p.fillRect(0, top, self.width(), self.height() - top - 1, wood)
        p.fillRect(0, top, self.width(), 1, theme.qcolor(tokens["bg-surface"]))
        p.fillRect(0, self.height() - 1, self.width(), 1, theme.qcolor(tokens["border-divider"]))
        p.end()
