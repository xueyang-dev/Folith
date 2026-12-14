"""The Studio is a second navigation surface on the same live job."""
from __future__ import annotations

# ruff: noqa: F811 - pytest fixtures imported from the window suite

from qt_client_window_test import client, qt_app  # noqa: F401
from qt_workbench_poll_test import _book_job
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from folith.qt import preferences
from folith.qt.selftest import open_job_and_wait


def _open(client, **fields):
    window = client["window"]
    window.settings.setValue(preferences.WORKSPACE_KEY, "studio")
    job = _book_job(client, 12)
    state = client["core"].load_job_state(job)
    state.update(p1_done=True, **fields)
    client["core"].save_job_state(job, state)
    open_job_and_wait(window, job)
    client["app"].processEvents()
    return window.workbench


def test_workspace_changes_on_reopen_only(client):
    window = client["window"]
    job = _book_job(client, 12)
    open_job_and_wait(window, job)
    b = window.workbench
    assert b.studio is None and b.stage_bar.track.isVisible()
    form = window._settings_form()
    assert form.workspace_box.currentData() == "workbench"
    form.workspace_box.setCurrentIndex(form.workspace_box.findData("studio"))
    assert b.studio is None
    window.show_home()
    open_job_and_wait(window, job)
    assert b.studio.isVisible() and b.stage_bar.track.isHidden()
    form.workspace_box.setCurrentIndex(form.workspace_box.findData("workbench"))
    assert b.studio.isVisible()
    window.show_home()
    open_job_and_wait(window, job)
    assert b.studio.isHidden() and b.studio.edit.isHidden() and b.stage_bar.track.isVisible()


def test_member_navigation_and_draft_veto(client, monkeypatch):
    b = _open(client)
    desk = b.studio
    desk.enter_workbench()
    members = desk.members
    assert len(members) == 5
    commands = []
    for signal in (b.startRequested, b.reviewAllRequested, b.reviewSelectedRequested,
                   b.retranslateRequested, b.deliverRequested):
        signal.connect(lambda *args: commands.append(args))
    assert b.select_segment(2)
    b.set_editor_text_for_test("未提交的段落")
    with monkeypatch.context() as patch:
        def failed(*args, **kwargs):
            raise OSError("full")

        patch.setattr(client["adapter"], "save_draft", failed)
        members["review"].click()
        assert b.current_page_id() == "translate" and b.has_unsaved_editor_text()
        assert members["translate"].isChecked()
    QTest.keyClick(members["review"], Qt.Key.Key_Return)
    assert b.tabs.currentWidget() is b.review_panel and members["review"].isChecked()
    assert client["core"].load_translation_drafts(b.job_id)["u2"]["text"] == "未提交的段落"
    members["deliver"].click()
    assert b.current_page_id() == "deliver"
    members["terms"].click()
    assert b.terms_open() and members["terms"].isChecked()
    members["translate"].click()
    assert not b.terms_open() and b.current_index() == 2
    assert b.draft_text() == "未提交的段落"
    members["details"].click()
    assert b.details_popover.isVisible() and members["details"].isChecked()
    b.details_popover.close()
    assert members["translate"].isChecked()
    desk.edit.click()
    assert b.current_index() == 2 and not commands


def test_queue_and_gate_stay_visible_while_browsing(client):
    b = _open(client, findings=[
        {"finding_id": "f1", "segment_index": 2, "severity": "blocking",
         "reason": "尚未解决的问题", "resolved": False},
        {"finding_id": "f2", "segment_index": 3, "severity": "blocking",
         "reason": "已经解决的问题", "resolved": True},
    ])
    desk = b.studio
    # Living Studio panorama opens first and focuses the pending reviewer seat automatically.
    assert desk.in_panorama()
    assert desk.stage.selected_seat_id() == "review-0"
    desk.enter_workbench(page="review")
    assert b.current_page_id() == "review"
    assert desk.members["review"].accessibleName() == "审校 · 1 待核"
    assert desk.members["deliver"].accessibleName() == "交付 · 1 项阻断"
    assert desk.members["deliver"].tone == "error" and desk.members["review"].tone == "attention"
    desk.members["translate"].click()
    b.apply_runtime({"status": "running", "progress_total": 12, "progress_completed": 6})
    assert b.current_page_id() == "translate"
    assert desk.members["translate"].fraction == 0.5
    assert desk.members["review"].attention and desk.members["deliver"].attention
    assert desk.members["translate"].isChecked() and not desk.members["review"].isChecked()
    b.load(b.job_id, b.config, b._state, list(b._all_rows), [], prepared={}, defer_projections=True)
    assert all(m.text().endswith("—") and not m.attention for m in desk.members.values())
    assert desk.edit.isEnabled() is False


def test_layout_and_reduced_motion(client, monkeypatch):
    from folith.qt.studios.portrait import portrait

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(client)
    window, app = client["window"], client["app"]
    desk = b.studio
    desk.enter_workbench()
    translate = desk.members["translate"]
    review = desk.members["review"]
    assert not review.fraction and "未启用" in review.accessibleDescription()
    for width, height in ((1440, 54), (1180, 50), (980, 48)):
        window.resize(width, 800)
        app.processEvents()
        assert window.width() == width
        assert desk.height() == height
        assert not desk.grab().isNull()
    desk.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    app.processEvents()
    assert desk.members["details"].x() > desk.members["deliver"].x()
    assert portrait("terms", 60, 2, "dark").devicePixelRatio() == 2
    assert portrait("terms", 60, 2, "dark") is portrait("terms", 60, 2, "dark")
    translate.setFocus()
    QTest.keyClick(translate, Qt.Key.Key_Tab)
    assert review.hasFocus()

    QTest.keyClick(review, Qt.Key.Key_Space)
    assert review.isChecked() and not review._motion.running("selection")
    assert not review._motion.running("action") and review._frame == 0
    b.apply_runtime({"status": "running", "progress_total": 123456789,
                     "progress_completed": 12345678})
    app.processEvents()
    assert desk.summary.isVisible() and desk.height() == 36
    assert len(desk.menu.actions()) == 5
    desk.actions["translate"].trigger()
    assert translate.isChecked() and b.current_page_id() == "translate"


def test_chapter_health_is_virtual_and_incremental(qt_app):
    from dataclasses import replace
    from folith.qt.studios.chapter_map import ChapterMap
    from folith.workbench_rows import WorkbenchRow

    rows = [WorkbenchRow(i, str(i), "s", "t" if i < 99 else "", "", False, False, False,
                         readonly=i == 1) for i in range(10000)]
    rail = ChapterMap()
    model = rail.model()
    queue = [{"segment_index": 2, "list_group": "must"},
             {"segment_index": 3, "list_group": "must"}]
    model.rebuild(rows, {}, {}, queue, [{"segment_index": 3}])
    assert model.rowCount() == 100
    assert model.chapters[0].counts == [96, 1, 1, 1, 1]
    assert model.chapters[0].pending == 2 and model.chapters[0].issue == 3
    assert "阻断 1" in model.index(0).data(Qt.ItemDataRole.AccessibleTextRole)
    assert model.index(99).data() == "第 9901–10000 段"
    rail.resize(224, 420)
    rail.show()
    rail.scrollToBottom()
    assert rail.uniformItemSizes() and rail.indexWidget(model.index(99)) is None
    changes = []
    model.dataChanged.connect(lambda start, *_: changes.append(start.row()))
    model.patch([replace(rows[9999], target="t")])
    assert changes == [99] and model.chapters[-1].counts == [1, 0, 0, 0, 99]
    rail.close()


def test_chapter_navigation_and_tools_preserve_the_editor(client, monkeypatch):
    b = _open(client)
    studio = b.studio
    calls = []
    for signal in (b.startRequested, b.reviewAllRequested, b.reviewSelectedRequested,
                   b.retranslateRequested, b.deliverRequested):
        signal.connect(lambda *args: calls.append(args))
    b.update_outline({"outline": {"nodes": [{"id": "a", "title": "开始"},
                                              {"id": "b", "title": "结尾"}]}},
                     {"nodes": {"a": dict(state="resolved", first_segment_index=0, last_segment_index=5),
                                "b": dict(state="resolved", first_segment_index=6, last_segment_index=11)}})
    assert studio.chapters.model().rowCount() == 2
    b.select_segment(2)
    b.set_editor_text_for_test("草稿")
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise OSError("full")

        patch.setattr(client["adapter"], "save_draft", fail)
        studio.combo.setCurrentIndex(1)
        studio.jump(1)
        assert b.current_index() == 2 and studio.combo.currentIndex() == 0
        assert b.has_unsaved_editor_text()
    studio.chapters.setCurrentIndex(studio.chapters.model().index(1))
    QTest.keyClick(studio.chapters, Qt.Key.Key_Return)
    assert b.current_index() == 6
    assert studio.editorial.chapter.fullText() == "结尾"
    assert client["core"].load_translation_drafts(b.job_id)["u2"]["text"] == "草稿"
    assert studio.edit.isHidden() and b.right_panel.isHidden()
    studio.tools.click()
    assert b.right_panel.isVisible() and studio.editorial.isHidden()
    studio.tools.click()
    assert b.right_panel.isHidden() and studio.editorial.isVisible()
    assert not calls


def test_studio_navigation_and_responsive_layout(client):
    from folith.qt.studios.portrait import portrait

    b = _open(client)
    s = b.studio
    # Give a 2-chapter outline to verify multi-chapter rail & zero toolbar overlap at medium widths.
    b.update_outline(
        {"outline": {"nodes": [{"id": "a", "title": "一  开篇"}, {"id": "b", "title": "二  终章"}]}},
        {"nodes": {
            "a": dict(state="resolved", first_segment_index=0, last_segment_index=5),
            "b": dict(state="resolved", first_segment_index=6, last_segment_index=11),
        }},
    )
    s.enter_workbench()
    window = client["window"]
    assert s.back_to_office.isVisible()
    for direction, key in ((Qt.LayoutDirection.LeftToRight, Qt.Key.Key_Right),
                           (Qt.LayoutDirection.RightToLeft, Qt.Key.Key_Left)):
        s.setLayoutDirection(direction)
        s.members["deliver"].setFocus()
        QTest.keyClick(s.members["deliver"], key)
        assert s.members["details"].hasFocus()
        assert s.members["translate"].isChecked()
    for role in s.members:
        assert not portrait(role, 60, 2, "dark").isNull()
    window.resize(1440, 873)
    client["app"].processEvents()
    b.update_outline(
        {"outline": {"nodes": [{"id": "a", "title": "一  开篇"}, {"id": "b", "title": "二  终章"}]}},
        {"nodes": {
            "a": dict(state="resolved", first_segment_index=0, last_segment_index=5),
            "b": dict(state="resolved", first_segment_index=6, last_segment_index=11),
        }},
    )
    assert s.rail.isVisible() and 220 <= s.rail.width() <= 240
    assert 296 <= s.editorial.width() <= 320
    s.collapse(True)
    assert s.rail.isHidden() and s.expand.isVisible()
    s.expand.click()

    # P1: Medium widths (1200/1152/1100/1024) must have 0 px toolbar widget overlap!
    for mid_w in (1200, 1152, 1100, 1024):
        window.resize(mid_w, 800)
        client["app"].processEvents()
        assert s.rail.isHidden()
        visible_tools = sorted(
            (w for w in b.toolbar_bar.findChildren(type(b.search_edit).__bases__[0])
             if w.parentWidget() is b.toolbar_bar and w.isVisible() and w.width() > 0),
            key=lambda w: w.x(),
        )
        for left_w, right_w in zip(visible_tools, visible_tools[1:]):
            assert left_w.geometry().right() < right_w.geometry().left(), (
                f"Toolbar overlap at {mid_w}px: {left_w} vs {right_w}"
            )

    window.resize(980, 800)
    client["app"].processEvents()
    assert window.width() == 980 and window.height() == 800
    assert s.combo.isVisible() and s.rail.isHidden()
    assert s.editorial.y() >= b.tabs.geometry().bottom()
    assert b.tabs.width() > 900


def test_editorial_decisions_and_usage(client, monkeypatch):
    from folith import privacy_mode
    from folith.qt.studios.editorial_desk import decision, usage_line

    b = _open(client)
    panel = b.studio.editorial
    monkeypatch.setattr(privacy_mode, "is_enabled", lambda: True)
    b.start_button.hide()
    b._delivery_preview = {}
    b._last_runtime = {"status": "running"}
    assert decision(b, 0, 0)[2] == "translate"
    assert decision(b, 0, 1)[2] == "fix"
    assert decision(b, 2, 1)[2] == "review"
    b._terms_blocked = True
    assert decision(b, 2, 1)[2] == "terms"
    b._terms_blocked = False
    b._delivery_preview = {"can_deliver": True}
    b.deliver_button.setEnabled(True)
    assert decision(b, 0, 0)[2] == "freeze"
    b._delivery_preview["snapshot"] = {"current": True}
    assert decision(b, 0, 0)[2] == "deliver"
    b._projections_loading = True
    assert decision(b, 0, 0) == ("—", "", "")
    b._projections_loading = False
    assert usage_line({}).count("未上报") == 2
    assert "未上报" in usage_line({"llm_usage": {"calls": 2, "total_tokens": 100}})
    assert "100" in usage_line({"llm_usage": {"calls": 2, "exact_token_calls": 2, "total_tokens": 100}})
    audit = dict(fully_local=True, disable_id="", coverage_complete=True, privacy_mode_only=True,
                 privacy_mode_started=True, all_calls_local=True, local_call_count=2)
    for fields, verified in (({}, True), ({"coverage_complete": False}, False),
                             ({"privacy_mode_started": False}, False),
                             ({"non_local_call_count": 1}, False), ({"local_call_count": 0}, False)):
        monkeypatch.setitem(b._state, "privacy_audit", {**audit, **fields})
        panel.refresh(0, 0)
        assert panel.privacy.fullText() == "隐私模式开启中"
        assert (panel.audit.fullText() == "本任务全程本机") == verified
    client["window"].refresh_privacy_mode()
    monkeypatch.setattr(privacy_mode, "is_enabled", lambda: False)
    client["window"].refresh_privacy_mode()
    assert panel.privacy.fullText() == "隐私模式已关闭"


def test_portrait_details_remain_clear(qt_app):
    from folith.qt.studios.portrait import FRAME_COUNT, ROLES, portrait

    for role in ROLES:
        idle_light = portrait(role, 68, 2, "light", frame=0)
        peak_light = portrait(role, 68, 2, "light", frame=2)
        idle_dark = portrait(role, 68, 2, "dark", frame=0)
        assert not idle_light.isNull() and not peak_light.isNull() and not idle_dark.isNull()
        assert idle_light.devicePixelRatio() == 2 and idle_dark.devicePixelRatio() == 2
        assert idle_light.toImage() != peak_light.toImage()
        assert idle_light.toImage() != idle_dark.toImage()
        for f in range(FRAME_COUNT):
            assert not portrait(role, 68, 2, "light", frame=f).isNull()


def test_editorial_desk_links_dividers_and_distinct_toolbar_icons(client):
    b = _open(client, findings=[
        {"finding_id": "f1", "segment_index": 2, "severity": "blocking",
         "reason": "请核对本章中的称谓。", "resolved": False},
    ])
    b.update_outline(
        {"outline": {"nodes": [{"id": "a", "title": "一"}, {"id": "b", "title": "二"}]}},
        {"nodes": {
            "a": dict(state="resolved", first_segment_index=0, last_segment_index=5),
            "b": dict(state="resolved", first_segment_index=6, last_segment_index=11),
        }},
    )
    b.studio.enter_workbench()
    desk = b.studio.editorial
    window = client["window"]
    window.resize(1440, 873)
    client["app"].processEvents()
    assert desk.top_rule.isVisible() and desk.footer_rule.isVisible()
    assert desk.review.accessibleName() == desk.review.text()
    assert not desk.grab().isNull()
    QTest.keyClick(desk.review, Qt.Key.Key_Return)
    assert b.current_page_id() == "review"
    window.resize(980, 800)
    client["app"].processEvents()
    assert desk.top_rule.isHidden() and desk.footer_rule.isHidden()
    assert not desk.grab().isNull()
    # Find & Replace and Concordance must not collapse to two identical magnifying glasses.
    assert b.find_replace_button.icon().pixmap(16, 16).toImage() != (
        b.concordance_button.icon().pixmap(16, 16).toImage()
    )
    # Studio keeps a single primary CTA in the Editorial Desk instead of duplicating it in the top bar.
    assert b.start_button.property("kind") == "secondary"


def test_living_studio_panorama_concurrency_and_inspection(client):
    b = _open(
        client,
        batch_plan={"concurrency": 4, "review_overlap_in_flight_cap": 2},
        findings=[
            {"finding_id": "f1", "segment_index": 5, "severity": "blocking",
             "reason": "称谓待确认", "resolved": False},
        ],
    )
    studio = b.studio
    app = client["app"]
    commands = []
    for signal in (b.startRequested, b.reviewAllRequested, b.reviewSelectedRequested,
                   b.retranslateRequested, b.deliverRequested):
        signal.connect(lambda *args: commands.append(args))

    # Started tasks open directly in the Living Editorial Studio panorama.
    assert studio.in_panorama()
    assert studio.panorama_host.isVisible() and b.tabs.isHidden()
    assert studio.back_to_office.isHidden()

    # Production runtime puts in_flight under stage_progress; with 1 in-flight batch out of 4,
    # ONLY translator-0 should be working and translators 1..3 must stay idle.
    b.apply_runtime({
        "status": "running",
        "stage_id": "translation",
        "stage_progress": {"unit": "批次", "completed": 2, "total": 6, "in_flight": [3]},
        "active_connection": {
            "label": "ProviderA · ModelA",
            "reviewer_label": "ProviderB · ModelB",
        },
        "progress_total": 12,
        "progress_completed": 6,
    })
    app.processEvents()

    stage = studio.stage
    visible_translators = [
        sid for sid in ("translate-0", "translate-1", "translate-2", "translate-3")
        if not stage._seats[sid].isHidden()
    ]
    visible_reviewers = [
        sid for sid in ("review-0", "review-1")
        if not stage._seats[sid].isHidden()
    ]
    assert len(visible_translators) == 4
    assert len(visible_reviewers) == 2
    assert stage._seats["translate-0"].state.activity == "working"
    assert "#3" in stage._seats["translate-0"].state.progress_text
    assert all(stage._seats[sid].state.activity == "idle"
               for sid in ("translate-1", "translate-2", "translate-3"))
    assert stage._seats["translate-0"].state.segment_index is None
    assert "1/4 路在途" in stage._zone_labels["translate"]
    assert "2 路并行" in stage._zone_labels["review"]

    # Real per-role active_connection (never settings dialog bench.config).
    assert stage._seats["translate-0"].state.connection == "ProviderA · ModelA"
    assert stage._seats["review-0"].state.connection == "ProviderB · ModelB"

    # Role-accurate inspector headings & state-driven primary CTA.
    stage.select_seat("review-0")
    assert studio.inspector.src_heading.text() == "待核原文"
    assert studio.inspector.tgt_heading.text() == "审校说明"
    assert studio.inspector.locate_btn.text() == "处理第 6 段"

    # When 4 real batches are in flight, all 4 translators become active.
    b.apply_runtime({
        "status": "running",
        "stage_id": "translation",
        "stage_progress": {"unit": "批次", "completed": 2, "total": 6, "in_flight": [1, 2, 3, 4]},
        "progress_total": 12,
        "progress_completed": 8,
    })
    app.processEvents()
    assert all(stage._seats[sid].state.activity == "working" for sid in visible_translators)
    assert "4/4 路在途" in stage._zone_labels["translate"]

    # Clicking any seated mascot updates LiveInspector with role-accurate headings & 0 model requests.
    stage._seats["translate-2"].click()
    assert stage.selected_seat_id() == "translate-2"
    assert studio.inspector.title.fullText() == "译员 3"
    assert studio.inspector.src_heading.text() == "翻译进度"
    assert studio.inspector.tgt_heading.text() == "工位说明"
    assert studio.inspector.locate_btn.text() == "查看实时译文"
    assert studio.inspector.src_body.text() not in ("", "—")
    assert not commands


def test_living_studio_disabled_review_has_zero_reviewers(client):
    b = _open(client)
    stage = b.studio.stage
    assert stage._seats["review-0"].isHidden()
    assert stage._seats["review-1"].isHidden()
    assert "未启用独立审校" in stage._review_disabled_note


def test_living_studio_handoff_workbench_roundtrip_and_draft_protection(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(client)
    studio = b.studio
    stage = studio.stage
    commands = []
    for signal in (b.startRequested, b.reviewAllRequested, b.reviewSelectedRequested,
                   b.retranslateRequested, b.deliverRequested):
        signal.connect(lambda *args: commands.append(args))

    # P1 #1: can_deliver=True WITHOUT snapshot.current MUST NOT claim delivered or run handoff!
    b._delivery_preview = {"can_deliver": True, "snapshot": {"current": False}}
    studio._refresh_panorama()
    assert stage._deliver_progress == 0.0
    assert stage.chief_tray.delivered is False
    assert "可冻结" in stage._seats["deliver"].state.pill
    assert "已递交" not in stage.chief_tray.subtitle

    # P2: Clicking the wider right edge of the floating pill text also selects the seat!
    deliver_seat = stage._seats["deliver"]
    stage.select_seat("translate-0")
    pill_edge = deliver_seat._pill_rect.center()
    pill_edge.setX(deliver_seat._pill_rect.right() - 4)
    QTest.mouseClick(stage, Qt.MouseButton.LeftButton, pos=pill_edge.toPoint())
    assert stage.selected_seat_id() == "deliver"
    assert studio.inspector.locate_btn.text() == "前往冻结交付"

    # P1: Clicking Chief Desk tray when ready-to-freeze ALWAYS opens Deliver page (even after Review!).
    b.start_button.hide()
    b.deliver_button.setEnabled(True)
    studio.enter_workbench(page="review")
    studio.show_panorama()
    stage.chief_tray.click()
    assert not studio.in_panorama()
    assert b.current_page_id() == "deliver"
    assert studio.editorial.primary.isHidden()  # no duplicate primary Freeze CTA on Deliver page

    studio.show_panorama()
    # Only snapshot.current=True proves a frozen delivery artifact exists and triggers handoff.
    b._delivery_preview = {"can_deliver": True, "snapshot": {"current": True}}
    studio._refresh_panorama()
    assert stage._deliver_progress == 1.0
    assert stage.chief_tray.delivered is True
    assert "已送达" in stage._seats["deliver"].state.pill

    # Clicking foreground Chief's Desk manuscript dossier opens the Deliver page in CAT Workbench.
    stage.chief_tray.click()
    assert not studio.in_panorama()
    assert b.tabs.isVisible() and studio.back_to_office.isVisible()
    assert b.current_page_id() == "deliver"
    assert not stage._timer.isActive()
    studio.visit("translate")

    # Returning to the office respects unsaved draft protection and saves cleanly when allowed.
    assert b.select_segment(2)
    b.set_editor_text_for_test("总编精修译文")
    with monkeypatch.context() as patch:
        def failed(*args, **kwargs):
            raise OSError("disk full")

        patch.setattr(client["adapter"], "save_draft", failed)
        studio.back_to_office.click()
        assert not studio.in_panorama() and b.has_unsaved_editor_text()

    studio.back_to_office.click()
    assert studio.in_panorama() and b.tabs.isHidden() and studio.back_to_office.isHidden()
    assert client["core"].load_translation_drafts(b.job_id)["u2"]["text"] == "总编精修译文"
    assert not commands


def test_living_studio_external_navigation_exits_panorama(client):
    b = _open(client)
    studio = b.studio
    assert studio.in_panorama()

    # P1 #2a: Project Library / review jump via show_segment_for_edit exits panorama & clears offscreen_hint.
    b.show_segment_for_edit(5)
    client["app"].processEvents()
    assert not studio.in_panorama()
    assert b.tabs.isVisible() and b.current_index() == 5 and studio.back_to_office.isVisible()
    assert not b.offscreen_hint.isVisible()

    # Return to panorama, then open Academic Report via show_page("report").
    studio.back_to_office.click()
    assert studio.in_panorama()
    b.show_page("report")
    assert not studio.in_panorama()
    assert b.tabs.isVisible() and b.current_page_id() == "report"


def test_living_studio_coverage_percent_and_terms_preferred_isolation(client):
    # P2 #6: 6 translated + 1 untranslated blocking segment out of 12 must report 50%, not 58%.
    pairs = [
        {"source": f"s{i}", "target": f"t{i}" if i < 6 else "", "reviewed": False, "segment_uid": f"u{i}"}
        for i in range(12)
    ]
    b = _open(
        client,
        pairs=pairs,
        findings=[
            {"finding_id": "f_empty", "segment_index": 7, "severity": "blocking",
             "reason": "空译文阻断", "resolved": False},
        ],
    )
    studio = b.studio
    assert studio.stage.chief_tray.percent == 50

    # P2 #7: Terms reads `preferred` and clears stale rows while _projections_loading is True.
    b.terms_panel._view = {"rows": [{"source": "Synthetic", "preferred": "合成"}]}
    studio._refresh_panorama()
    assert studio.stage._seats["terms"].state.sample_source == "Synthetic"
    assert studio.stage._seats["terms"].state.sample_target == "合成"

    b._projections_loading = True
    studio._refresh_panorama()
    assert studio.stage._seats["terms"].state.sample_source == "—"
    assert studio.stage._seats["terms"].state.sample_target == "—"
    b._projections_loading = False


def test_living_studio_responsive_themes_hit_testing_and_rtl(client):
    b = _open(
        client,
        batch_plan={"concurrency": 4, "review_overlap_in_flight_cap": 2},
        findings=[
            {"finding_id": "f1", "segment_index": 5, "severity": "blocking",
             "reason": "待核", "resolved": False},
        ],
    )
    studio = b.studio
    stage = studio.stage
    window, app = client["window"], client["app"]

    # P2 #4: Real center-point hit testing across desktop, narrow/tall, and stacked sizes!
    for w, h, theme_name in (
        (1440, 873, "light"),
        (1440, 873, "dark"),
        (1100, 820, "light"),
        (1024, 900, "light"),
        (980, 800, "light"),
    ):
        window.settings.setValue("appearance/theme", theme_name)
        window.apply_theme_preference()
        window.resize(w, h)
        app.processEvents()
        app.processEvents()
        assert studio.in_panorama()
        assert not stage.grab().isNull()
        for sid in list(stage._seat_order):
            seat = stage._seats[sid]
            center = seat.geometry().center()
            assert stage.childAt(center) is seat, f"Hit-test mismatch for {sid} at {w}x{h}"
            QTest.mouseClick(seat, Qt.MouseButton.LeftButton)
            assert stage.selected_seat_id() == sid

    # Verify responsive layout positions
    window.resize(1440, 873)
    app.processEvents()
    assert studio.inspector.x() > stage.x()
    window.resize(980, 800)
    app.processEvents()
    assert studio.inspector.y() >= stage.geometry().bottom()

    # RTL mirrors left/right seat positions cleanly.
    window.resize(1440, 873)
    stage.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    stage._layout_overlays()
    app.processEvents()
    assert stage._seats["details"].x() > stage._seats["deliver"].x()
