"""Opt-in Living Editorial Studio: Panoramic Office <-> Full Folith CAT Workbench."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QGridLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from .. import adapter, components, i18n, icons, stage, style, theme
from .chapter_map import ChapterMap
from .editorial_desk import EditorialDesk
from .inspector import LiveInspector
from .member import Member
from .stage_adapter import build_stage_projection
from .scene import StudioStage

#: Fixed horizontal chrome of one Member seat (plaque padding, avatar, status
#: dot and text margins).  ``Member`` paints the label in the remaining width;
#: compacting must use the same budget so a narrow platform font does not flip
#: the summary bar state right at a resize boundary (Linux 980px flake, OC-318).
_MEMBER_TEXT_RESERVED = 72


class _CompactBar(QWidget):
    """Compact 5-member wooden desk strip shown when inspecting inside the CAT Workbench layer."""

    def __init__(self, desk: StudioDesk) -> None:
        super().__init__(desk)
        self.desk = desk
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(0)

    @property
    def members(self):
        return self.desk.members

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self.desk.summary.isHidden():
            return
        tokens = theme.tokens(style.current_theme())
        p = QPainter(self)
        bg = theme.qcolor(tokens["bg-surface-subtle"])
        p.fillRect(self.rect(), bg)
        p.fillRect(0, 0, self.width(), 1, theme.qcolor(tokens["border-hairline"]))
        p.fillRect(0, self.height() - 1, self.width(), 1, theme.qcolor(tokens["border-divider"]))
        p.end()


class StudioDesk(QWidget):
    """Unified Living Editorial Studio controller managing Panorama <-> CAT Workbench layers."""

    def __init__(self, bench) -> None:
        super().__init__(bench)
        self.bench = bench
        self.enabled = False
        self._initial = False
        self._panorama = True
        self._last_stage_view: dict = {"steps": []}
        self._last_blocking = 0
        self._last_panorama = None
        self._model_rows = None
        self._opening = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- Layer A: Panoramic Living Office (StudioStage + LiveInspector) ----
        self.panorama_host = QWidget(self)
        self.panorama_grid = QGridLayout(self.panorama_host)
        self.panorama_grid.setContentsMargins(0, 0, 0, 0)
        self.panorama_grid.setSpacing(12)
        self.stage = StudioStage(self.panorama_host)
        self.inspector = LiveInspector(bench)
        self.panorama_grid.addWidget(self.stage, 0, 0)
        self.panorama_grid.addWidget(self.inspector, 0, 1)
        self.panorama_grid.setColumnStretch(0, 1)
        self.panorama_grid.setRowStretch(0, 1)
        self._panorama_narrow: bool | None = None
        outer.addWidget(self.panorama_host, 1)

        # ---- Layer B: Compact 5-member strip (for Workbench layer) -------------
        self.bar = _CompactBar(self)
        outer.addWidget(self.bar, 0)

        self.members: dict[str, Member] = {}
        self.summary = QPushButton(self.bar)
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.menu = QMenu(self.summary)
        self.summary.setMenu(self.menu)
        components.enable_menu_enter(self.summary)
        self.summary.hide()
        self.actions = {}
        for role, template in (("details", "主编 · {status}"), ("terms", "术语 · {status}"),
                               ("translate", "译员 · {status}"), ("review", "审校 · {status}"),
                               ("deliver", "交付 · {status}")):
            member = Member(role, template, self.bar)
            member.present("—")
            self.members[role] = member
            self.bar.row.addWidget(member, 1)
            member.clicked.connect(lambda checked=False, key=role: self.visit(key))
            action = self.menu.addAction(member.text())
            action.setCheckable(True)
            action.triggered.connect(member.click)
            self.actions[role] = action
        self.bar.row.addWidget(self.summary)

        # ---- Shared top-bar navigation & workbench layer controls --------------
        self.back_to_office = QPushButton(i18n.tr("返回编辑部"))
        self.back_to_office.setIcon(icons.icon("chevron-left", 14, "text-secondary"))
        style.set_button(self.back_to_office, "secondary", small=True)
        self.back_to_office.clicked.connect(self.show_panorama)
        self.back_to_office.hide()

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
        for widget in (self.back_to_office, self.expand, self.combo):
            bench.stage_bar.layout().insertWidget(1, widget)
        for widget in (self.expand, self.tools):
            style.set_button(widget, "secondary", small=True)

        collapse.clicked.connect(lambda: self.collapse(True))
        self.expand.clicked.connect(lambda: self.collapse(False))
        self.tools.toggled.connect(self.toggle_tools)
        self.chapters.clicked.connect(lambda idx: self.jump(idx.row()))
        self.chapters.enteredChapter.connect(self.jump)
        self.combo.activated.connect(self.jump)

        # Wire Living Stage <-> Inspector <-> Full CAT Workbench
        self.stage.seatSelected.connect(self._on_stage_seat_selected)
        self.stage.openWorkbenchRequested.connect(self.enter_workbench)
        self.inspector.openWorkbenchRequested.connect(self._open_from_inspector)
        self.inspector.locateRequested.connect(lambda idx: self.enter_workbench(segment_index=idx))
        self.inspector.openPageRequested.connect(lambda page: self.enter_workbench(page=page))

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

    # ---- Layer switching (Living Studio Panorama <-> Full CAT Workbench) ---
    def in_panorama(self) -> bool:
        return self.enabled and self._panorama and self.bench.task_started()

    def show_panorama(self) -> None:
        """Close manuscript and smoothly return to the Living Editorial Studio panorama."""
        if not self.enabled or not self.bench.task_started():
            return
        if not self._panorama and not self.bench.flush_draft():
            self.bench.focus_editor()
            return
        self._panorama = True
        self.arrange()
        self._refresh_panorama()

    def leave_panorama(self) -> None:
        """Exit the panoramic view into the CAT Workbench when an explicit navigation occurs."""
        if not self.in_panorama():
            return
        self._panorama = False
        self._initial = False
        self.arrange()
        self.sync_selection()
        self.bench._layout_translation_columns()
        self.bench._update_offscreen_hint()
        QTimer.singleShot(0, self, self.bench._update_offscreen_hint)

    def enter_workbench(self, page: str | None = None, segment_index: int | None = None) -> None:
        """Open the delivered manuscript into the full shared Folith CAT Workbench."""
        if not self.enabled:
            return
        self._panorama = False
        self._initial = False
        self.arrange()
        if segment_index is not None:
            self.locate(segment_index)
        elif page:
            self.visit(page)
        else:
            self.sync_selection()
            self.bench._layout_translation_columns()
        self.bench._update_offscreen_hint()
        QTimer.singleShot(0, self, self.bench._update_offscreen_hint)

    def _open_from_inspector(self):
        seat = self.stage.selected_state()
        if seat and seat.review_id:
            self.enter_workbench(page="review")
            if self.bench.current_page_id() == "review":
                self.bench.review_panel.select_item_id(seat.review_id)
        else:
            self.enter_workbench(page="translate")

    def _on_stage_seat_selected(self, _seat_id: str) -> None:
        self.inspector.show_seat(self.stage.selected_state())

    def _refresh_panorama(self) -> None:
        if not self.in_panorama():
            return
        proj = build_stage_projection(
            self.bench, self.chapters.model(), self._last_stage_view, self._last_blocking
        )
        if self._opening:
            proj = {**proj, "loading": True}
        if proj != self._last_panorama:
            self.stage.apply_projection(**proj)
            self._last_panorama = proj
        self.inspector.show_seat(self.stage.selected_state())

    # ---- Lifecycle & Layout ------------------------------------------------
    def open_task(self, enabled: bool) -> None:
        self.enabled = self._initial = enabled
        self._panorama = enabled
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
        self._model_rows = None
        self.tools.setChecked(False)
        self._last_panorama = None
        self.stage.reset_task()
        self.setVisible(enabled)
        self.arrange()
        if enabled:
            self._opening = True
            self._refresh_panorama()
            self._opening = False
        self.bench._layout_translation_columns()
        self.edit.setEnabled(False)

    def collapse(self, value: bool) -> None:
        self.collapsed = value
        self.arrange()

    def toggle_tools(self, checked: bool) -> None:
        self.tools.setText(i18n.tr("返回总编桌") if checked else i18n.tr("段落工具"))
        self.arrange()
        self.bench._layout_translation_columns()

    def _layout_panorama(self, narrow: bool) -> None:
        if self._panorama_narrow == narrow:
            return
        self._panorama_narrow = narrow
        self.panorama_grid.removeWidget(self.stage)
        self.panorama_grid.removeWidget(self.inspector)
        self.stage.setMinimumHeight(280 if narrow else 340)
        self.inspector.set_narrow(narrow)
        if narrow:
            self.panorama_grid.addWidget(self.stage, 0, 0)
            self.panorama_grid.addWidget(self.inspector, 1, 0)
            self.panorama_grid.setColumnStretch(0, 1)
            self.panorama_grid.setColumnStretch(1, 0)
            self.panorama_grid.setRowStretch(0, 1)
            self.panorama_grid.setRowStretch(1, 0)
        else:
            self.panorama_grid.addWidget(self.stage, 0, 0)
            self.panorama_grid.addWidget(self.inspector, 0, 1)
            self.panorama_grid.setColumnStretch(0, 1)
            self.panorama_grid.setColumnStretch(1, 0)
            self.panorama_grid.setRowStretch(0, 1)
            self.panorama_grid.setRowStretch(1, 0)

    def arrange(self) -> None:
        b = self.bench
        started = b.task_started()
        active = self.enabled and started
        pano = active and self._panorama
        # The panorama reads review facts without pretending the hidden review
        # page is on screen; the save/poll path updates facts via allow_hidden.
        b.review_panel.follow_host_page()
        width = b.window().width()

        # Body stretch switches cleanly between Full Panorama (Page A) and CAT Workbench (Page B)
        if pano:
            self.panorama_host.show()
            self.bar.hide()
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
            b._body.setStretchFactor(self, 1)
            b._body.setStretchFactor(b.workspace_grid, 0)
            self._layout_panorama(width <= 980)
            b.tabs.hide()
            self.rail.hide()
            self.editorial.hide()
            self.combo.hide()
            self.expand.hide()
            self.tools.hide()
            self.edit.hide()
            self.back_to_office.hide()
            return

        # Workbench layer (or Classic Workbench when self.enabled is False)
        self.panorama_host.hide()
        self.bar.setVisible(self.enabled)
        b._body.setStretchFactor(self, 0)
        b._body.setStretchFactor(b.workspace_grid, 1)
        b.tabs.show()
        self.back_to_office.setVisible(active)

        translation = b.current_page_id() == "translate"
        narrow = width <= 980 or (not translation and width < 1240)
        tools = translation and self.tools.isChecked()
        self.tools.setVisible(active and translation and bool(b._all_rows))
        single_chapter = self.chapters.model().rowCount() <= 1
        # Keep >= 660 px for the central CAT editor & toolbar: collapse the 224 px chapter rail
        # into the top-bar dropdown whenever width < 1280 or the book has only a single scope.
        drawer = (
            narrow or width < 1280 or single_chapter
            or (not translation and width < 1400)
            or (translation and b.left_open()) or tools
        )
        self.combo.setVisible(active and drawer and not single_chapter)
        self.expand.setVisible(active and not drawer and self.collapsed)
        self.rail.setVisible(active and not drawer and not self.collapsed)
        if active and (self.editorial.narrow != narrow or b.workspace_grid.indexOf(self.editorial) < 0):
            grid = b.workspace_grid
            grid.removeWidget(self.editorial)
            grid.addWidget(self.editorial, 1 if narrow else 0, 1 if narrow else 2)
            self.editorial.arrange(narrow)
        self.editorial.setVisible(active and not tools)
        if self.enabled:
            self._fit()

    def jump(self, number: int) -> None:
        if number >= 0:
            self.locate(self.chapters.model().chapters[number].first)

    def locate(self, index: int) -> None:
        b = self.bench
        if not b.flush_draft():
            self.follow()
            b.focus_editor()
            return
        self._initial = False
        if self._panorama:
            self._panorama = False
            self.arrange()
        if b.terms_open():
            b._set_left_panel("terms", False, remember=False)
        b.show_segment_for_edit(index)
        self.follow()

    def follow(self) -> None:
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

    def patch(self, rows) -> None:
        self.chapters.model().patch(rows)
        self.follow()
        if self.in_panorama():
            self._refresh_panorama()
        elif self.enabled:
            self.arrange()

    def rebuild(self, *, refresh=True) -> None:
        b = self.bench
        loading = b._projections_loading
        self._model_rows = b._all_rows
        self.chapters.model().rebuild([] if loading else b._all_rows,
            b._outline_payload.get("outline") or {}, b._outline_mapping,
            [] if loading else b._review_items, [] if loading else b.blocking_items())
        self.follow()
        if self.in_panorama():
            if refresh:
                self._refresh_panorama()
        elif self.enabled:
            self.arrange()

    def visit(self, role: str) -> None:
        b = self.bench
        self._initial = False
        if not b.flush_draft():
            self.sync_selection()
            b.focus_editor()
            return
        if self._panorama:
            self._panorama = False
            self.arrange()
        if role == "translate" and b.terms_open():
            b._set_left_panel("terms", False, remember=False)
        if role == "terms":
            b._set_left_panel("terms", True, remember=False)
        elif role == "details" and not b.task_started():
            b.show_page("translate")
        else:
            b.show_page(role)
        self.sync_selection()

    def sync_edit(self) -> None:
        if not self.enabled:
            return
        b = self.bench
        if b._projections_loading or not b.task_started() or self._panorama:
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
        # Avoid duplicating ReviewPanel's own in-page "修改译文" CTA when on the review page.
        self.edit.setVisible(
            self.edit.isEnabled()
            and b.current_page_id() not in ("translate", "review")
            or (self.edit.isEnabled() and b.current_page_id() == "translate" and b.terms_open())
        )
        self.editorial.sync_decision()

    def edit_current(self) -> None:
        b = self.bench
        if self._panorama:
            self.enter_workbench()
            return
        if not b.flush_draft():
            b.focus_editor()
            return
        self._initial = False
        if b.current_page_id() == "review":
            b.review_panel.edit_button.click()
        elif b.current_index() >= 0:
            self.locate(b.current_index())

    def sync_selection(self) -> None:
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
        self.edit.setVisible(
            not self._panorama and self.edit.isEnabled()
            and page not in ("translate", "details", "review")
        )
        self.arrange()

    def refresh(self, view: dict, blocking: int) -> None:
        if not self.enabled:
            return
        self._last_stage_view = view
        self._last_blocking = blocking
        b = self.bench
        started = b.task_started()
        loading = b._projections_loading
        steps = {item["id"]: item for item in view["steps"]}
        review = b.review_panel.view() if not loading else {}
        must = (review.get("group_counts") or {}).get("must")
        ready = started and not loading
        key = (b.job_id, loading, b._review_key, len(b._all_rows))
        if key != self.revision or self._model_rows is not b._all_rows:
            self.revision = key
            self.rebuild(refresh=False)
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
                    button.present(str(count), tone="done" if terms.get("frozen") else "idle",
                                   fraction=float(bool(terms.get("frozen"))))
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
            self.arrange()
        elif self.enabled:
            # Status labels just changed; re-evaluate the compact seat budget
            # immediately instead of waiting for the next resize/layout event.
            self._fit()
        self._refresh_panorama()

    def _fit(self) -> None:
        if self.in_panorama():
            return
        seat = max(1, self.width() // len(self.members))
        compact = any(
            button.fontMetrics().horizontalAdvance(button.text())
            + _MEMBER_TEXT_RESERVED > seat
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
            height = 48
        else:
            height = 54 if self.width() >= 1320 else 50
        if self.bar.height() != height:
            self.bar.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        if self.height() != height:
            self.setFixedHeight(height)

    def _stop_animations(self) -> None:
        stage = getattr(self, "stage", None)
        if stage is not None:
            stage.stop_animations()
        for member in getattr(self, "members", {}).values():
            member._motion.stop_all(finalize=True)
            member._finish_action()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._stop_animations()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop_animations()
        super().closeEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.arrange()
