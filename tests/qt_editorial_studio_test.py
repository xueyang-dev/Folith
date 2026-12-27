"""The Studio is a second navigation surface on the same live job."""
from __future__ import annotations

import re
import sys
import time

# ruff: noqa: F811 - pytest fixtures imported from the window suite

import pytest
from qt_client_window_test import client, qt_app  # noqa: F401
from qt_workbench_poll_test import _book_job
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from folith.qt import preferences
from folith.qt.selftest import open_job_and_wait

# The 20% margin is for the wider Linux and Windows fonts; there the text only
# has to fit.
_ROOM_SHARE = 0.80 if sys.platform == "darwin" else 1.0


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


def _quiesce_poll(window, app, timeout=10.0):
    """Stop the 1 s poll and wait out a read it already submitted.

    ``timer.stop()`` alone is not enough: an in-flight read still lands later
    and replaces a synthetic runtime with the one on disk (OC-331/342/343).
    """
    window.timer.stop()
    deadline = time.monotonic() + timeout
    quiet = 0
    while quiet < 3:
        assert time.monotonic() < deadline, "background state load never settled"
        app.processEvents()
        quiet = 0 if window._state_load_in_flight else quiet + 1
        time.sleep(0.005)


def test_workspace_changes_on_reopen_only(client):
    window = client["window"]
    job = _book_job(client, 12)
    open_job_and_wait(window, job)
    b = window.workbench
    assert b.studio is None and b.stage_bar.track.isVisible()
    form = window._settings_form()
    assert form.workspace_picker.workbench.isChecked()
    form.workspace_picker.studio.click()
    assert b.studio is None
    window.show_home()
    open_job_and_wait(window, job)
    assert b.studio.isVisible() and b.stage_bar.track.isHidden()
    form.workspace_picker.workbench.click()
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


def test_review_breakdown_and_missing_delivery_link(client):
    b = _open(client, translation_core_review_required=True, findings=[
        {"finding_id": "f1", "segment_index": 5, "severity": "blocking",
         "reason": "请核对译名", "resolved": False},
    ])
    overview = b.studio.stage.overview.pages
    assert overview["review"].detail == "待审校 6 段"
    assert overview["deliver"].detail == "1 项阻断"
    assert b.studio.members["review"].accessibleName() == "审校 · 待审校 6 段"
    b.studio.enter_workbench("review")
    client["app"].processEvents()
    assert "待审校 6 段" in b.review_panel.queue_summary.text()
    assert "交付阻断 1 项" in b.review_panel.queue_summary.text()
    b.studio.members["deliver"].click()
    client["app"].processEvents()
    assert "第 7–12 段尚未翻译" in b.delivery._status[2]
    assert "交付阻断 1 项" in b.delivery._status[2]
    assert b.delivery.fix_button.text() == "处理 1 个交付阻断项"
    assert "译文为空" not in b.delivery._status[2]
    assert "正文段落译文不能为空" not in b.delivery._status[2]
    assert b.delivery.locate_missing.isVisible()
    b.delivery.locate_missing.click()
    assert b.current_page_id() == "translate" and b.current_index() == 6

    _quiesce_poll(client["window"], client["app"])
    client["window"].resolve_findings(["f1"], client["adapter"].RESOLVE_CONFIRMED, "")
    _quiesce_poll(client["window"], client["app"])
    b.studio.show_panorama()
    client["app"].processEvents()
    assert overview["review"].detail == "待审校 6 段"
    assert "阻断" not in overview["deliver"].detail
    assert b.review_panel.queue_summary.text() == "待审校 6 段"
    assert "交付阻断" not in b.delivery._status[2]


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
    assert not desk.stage._timer.isActive()
    assert all(seat.pose == ("rest", 0) for seat in desk.stage._seats.values())
    desk.enter_workbench()
    translate = desk.members["translate"]
    review = desk.members["review"]
    assert not review.fraction and "未启用" in review.accessibleDescription()
    # 五位成员在顶栏里，占步骤条的位置：不再多一条横带，顶栏高度也不随宽度变。
    assert b.header.isAncestorOf(desk.bar) and desk.height() == 0
    heights = set()
    for width in (1440, 1180, 980):
        window.resize(width, 800)
        app.processEvents()
        assert window.width() == width
        heights.add(b.header.height())
        assert b.header.rect().contains(
            desk.bar.geometry().translated(desk.bar.parentWidget().mapTo(b.header, QPoint(0, 0))))
        assert not desk.bar.grab().isNull()
    assert len(heights) == 1
    window.resize(1440, 800)
    desk.bar.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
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
    monkeypatch.setattr(b.header, "middle_room", lambda: 260)   # 顶栏中间只剩这么宽
    desk._fit()
    app.processEvents()
    assert desk.summary.isVisible() and desk.members["translate"].isHidden()
    assert desk.bar.width() <= 260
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
    # 右侧默认是段落工具；按下「总编桌」才换过去，再按一次回来。
    assert studio.edit.isHidden() and b.right_panel.isVisible() and studio.editorial.isHidden()
    studio.desk_toggle.click()
    assert b.right_panel.isHidden() and studio.editorial.isVisible()
    studio.desk_toggle.click()
    assert b.right_panel.isVisible() and studio.editorial.isHidden()
    assert not calls


def test_studio_navigation_and_responsive_layout(client, monkeypatch):
    from folith.qt.studios.portrait import portrait

    # Supply the same two chapters on the opening and background outline reads.
    outline = {"outline": {"nodes": [{"id": "a", "title": "一  开篇"}, {"id": "b", "title": "二  终章"}]}}
    mapping = {"nodes": {
        "a": dict(state="resolved", first_segment_index=0, last_segment_index=5),
        "b": dict(state="resolved", first_segment_index=6, last_segment_index=11),
    }}
    monkeypatch.setattr(client["adapter"], "task_outline", lambda *args, **kwargs: outline)
    monkeypatch.setattr(client["adapter"], "outline_mapping", lambda *args, **kwargs: mapping)
    b = _open(client)
    s = b.studio
    b.update_outline(outline, mapping)
    s.enter_workbench()
    window = client["window"]
    window.resize(1440, 873)
    client["app"].processEvents()
    assert s.back_to_office.isVisible()
    s.desk_toggle.click()
    for direction, key in ((Qt.LayoutDirection.LeftToRight, Qt.Key.Key_Right),
                           (Qt.LayoutDirection.RightToLeft, Qt.Key.Key_Left)):
        s.bar.setLayoutDirection(direction)
        s.members["deliver"].setFocus()
        QTest.keyClick(s.members["deliver"], key)
        assert s.members["details"].hasFocus()
        assert s.members["translate"].isChecked()
    for role in s.members:
        assert not portrait(role, 60, 2, "dark").isNull()
    window.resize(1440, 873)
    client["app"].processEvents()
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
    from folith.qt.studios.portrait import FRAME_COUNT, ROLES, SETTLE_FRAMES, portrait

    assert FRAME_COUNT == 30
    for role in ROLES:
        light = portrait(role, 68, 2, "light")
        dark = portrait(role, 68, 2, "dark")
        assert light.devicePixelRatio() == dark.devicePixelRatio() == 2
        assert light.toImage() != dark.toImage()
        poses = [light.toImage()]
        for action in ("work", "handoff", "rest"):
            frames = [portrait(role, 68, 2, "light", f, action) for f in range(FRAME_COUNT)]
            assert all(not pix.isNull() for pix in frames)
            if action == "rest":
                assert frames[0].toImage() != poses[0]
                assert frames[0].toImage() == portrait(role, 68, 2, "light", SETTLE_FRAMES - 1, "settle").toImage()
            else:
                assert frames[0].toImage() == poses[0]
            peak = frames[FRAME_COUNT // 2].toImage()
            assert peak not in poses
            poses.append(peak)


def test_translator_writes_on_stationary_sheet(qt_app):
    from folith.qt.studios.portrait import FRAME_COUNT, portrait

    # The bottom and left corners of the paper must stay fixed while the pencil moves.
    frames = [portrait("translate", 160, 1, "light", i, "work", layer="desk").toImage()
              for i in range(FRAME_COUNT)]
    for corner in ((88, 125, 16, 12), (118, 148, 22, 10)):
        sample = frames[0].copy(*corner)
        assert any(sample.pixelColor(x, y).alpha() for x in range(sample.width()) for y in range(sample.height()))
        assert all(frame.copy(*corner) == sample for frame in frames)
    assert frames[0].copy(115, 75, 65, 40) != frames[15].copy(115, 75, 65, 40)
    for i in range(FRAME_COUNT):
        asleep = portrait("translate", 160, 1, "light", i, "rest")
        assert asleep.toImage() == portrait("translate", 160, 1, "light", i, "rest", layer="body").toImage()


def test_mascot_stage_changes_and_delivery(client, monkeypatch):
    from folith.qt.studios.portrait import SETTLE_FRAMES

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    b = _open(client, batch_plan={"concurrency": 2})
    stage = b.studio.stage
    seats = stage._seats
    tick = 150
    monkeypatch.setattr(stage, "_tick", lambda: tick)
    b.apply_runtime({"status": "running", "stage_id": "document_processing"})
    assert seats["details"].pose == ("work", 0)
    b.apply_runtime({"status": "running", "stage_id": "terminology"})

    def step(frames):
        nonlocal tick
        tick += frames
        stage._advance_tick()

    def check_trip(sid, target):
        seat = seats[sid]
        home = seat.geometry()
        trip = stage._trips[sid]
        assert trip.target == target and seat.pose == ("carry", 0)
        if sid == "terms":
            step(trip.travel // 2)
            corner = seat.geometry()
            assert corner.left() > home.right()
            assert corner.bottom() < home.bottom()
        step(trip.travel + 15 - trip.elapsed)
        assert seat.pose == ("offer", 15) and seats[target].pose == ("receive", 15)
        assert seat.geometry() != home
        gap = abs(seat.geometry().center().x() - seats[target].geometry().center().x())
        assert 0.6 * seat._sprite_h < gap < 1.2 * seat._sprite_h
        step(15)
        assert seat.pose[0] == "return"
        if sid == "terms":
            assert seat.x() > seats[target].x()
            step(trip.travel // 2)
            assert seat.geometry() == corner
        step(trip.duration - trip.elapsed + SETTLE_FRAMES)
        assert seat.geometry() == home and seat.pose[0] == "rest"

    check_trip("details", "terms")
    b.apply_runtime({"status": "running", "stage_id": "translation",
                     "stage_progress": {"in_flight": [1, 2]}})
    first, second = seats["translate-0"].pose, seats["translate-1"].pose
    assert first[0] == second[0] == "work" and first[1] != second[1]
    check_trip("terms", "translate-1")
    monkeypatch.setitem(b.review_panel._view, "readiness", {"status": "pending", "required": True})
    b.apply_runtime({"status": "running", "stage_id": "segment_review"})
    assert list(stage._trips) == ["translate-1"]
    check_trip("translate-1", "review-0")
    b.apply_runtime({"status": "paused", "stage_id": "segment_review"})
    assert not stage._trips
    step(SETTLE_FRAMES)
    assert seats["review-0"].pose[0] == "rest"
    b.apply_runtime({"status": "running", "stage_id": "segment_review"})
    b.begin_operation(b.job_id, "打包", studio_role="deliver")
    courier = seats["deliver"]
    home = courier.geometry()
    assert courier.pose[0] == "work" and stage.parcel.isHidden()
    check_trip("review-0", "deliver")
    b.apply_runtime({"status": "completed"})
    b.end_operation(b.job_id)
    assert stage.parcel.isHidden() and stage._deliver_progress == 0
    b._delivery_preview = {"snapshot": {"current": True}}
    b.studio._refresh_panorama()
    from folith.qt.studios.scene import (
        DELIVERY_HANDOFF_FRAMES, DELIVERY_PLACE_FRAMES,
        DELIVERY_TRAVEL_FRAMES)
    journey = stage._trips["deliver"]
    assert journey.duration == DELIVERY_HANDOFF_FRAMES == 21
    assert round(journey.handoff_ms) == 700
    assert courier.pose[0] == "carry" and not stage.parcel.isEnabled()
    assert stage.parcel.isVisible()
    halfway = courier._sprite_h
    step(DELIVERY_TRAVEL_FRAMES // 2)
    assert courier.pose[0] == "carry" and courier.geometry() != home
    step(journey.travel - journey.elapsed)
    assert courier.pose[0] == "offer"
    assert courier._sprite_h >= halfway > home.height() - 34
    assert courier.geometry().bottom() <= stage.chief_tray.y()
    step(DELIVERY_PLACE_FRAMES // 2)
    assert .3 < stage._deliver_progress < .7
    step(journey.travel + journey.transfer_frames - journey.elapsed)
    assert courier.pose[0] == "return" and stage.parcel.isEnabled()
    package = stage.parcel.geometry()
    assert stage.childAt(package.center()) is stage.parcel
    assert not package.intersects(stage.chief_tray.geometry())
    step(journey.duration - journey.elapsed)
    assert courier.geometry() == home and courier.pose == ("rest", 0)
    assert stage.parcel.geometry() == package
    assert not stage._timer.isActive()
    QTest.mouseClick(stage.parcel, Qt.MouseButton.LeftButton)
    assert not b.studio.in_panorama() and b.current_page_id() == "deliver"
    assert not stage._timer.isActive()


def test_delivery_interrupted_or_revoked(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    b = _open(client)
    stage = b.studio.stage
    courier = stage._seats["deliver"]
    home = courier.geometry()
    tick = 120
    monkeypatch.setattr(stage, "_tick", lambda: tick)
    b._delivery_preview = {"snapshot": {"current": True}}
    b.studio._refresh_panorama()
    journey = stage._trips["deliver"]
    tick = journey.start + 5
    stage._advance_tick()
    assert courier.geometry() != home
    assert stage._timer.isActive()
    b._delivery_preview = {"snapshot": {"current": False}}
    b.studio._refresh_panorama()
    assert stage.parcel.isHidden() and courier.geometry() == home and not stage._trips
    assert not courier._pill_rect.isEmpty()
    assert not stage._timer.isActive()
    b._delivery_preview = {"snapshot": {"current": True}}
    b.studio._refresh_panorama()
    journey = stage._trips["deliver"]
    tick = journey.start + 5
    stage._advance_tick()
    b.studio.enter_workbench()
    assert not stage._trips and not stage._timer.isActive()
    b.studio.show_panorama()
    client["app"].processEvents()
    # Switching layouts can resize the panorama. Check the current desk anchor.
    from folith.qt import style
    from folith.qt.studios.scene import ANCHORS

    table = ANCHORS["dark" if style.current_theme() == "dark" else "light"]
    desk = stage._to_stage(*table["deliver_home"][:2])
    assert abs(courier.geometry().center().x() - desk.x()) < 2
    assert abs(courier.geometry().bottom() - desk.y() - 5) < 2
    assert stage.parcel.isEnabled() and stage.parcel.isVisible()
    assert not courier._pill_rect.isEmpty()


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
    b.studio.desk_toggle.click()
    client["app"].processEvents()
    assert desk.top_rule.isVisible() and desk.footer_rule.isVisible()
    assert desk.preview.isVisible() and desk.reason.isHidden()
    assert desk.note_text.text() == "请核对本章中的称谓。"
    assert desk.review.accessibleName() == desk.review.text()
    assert not desk.grab().isNull()
    QTest.keyClick(desk.review, Qt.Key.Key_Return)
    assert b.current_page_id() == "review"
    window.resize(980, 800)
    client["app"].processEvents()
    assert desk.top_rule.isHidden() and desk.footer_rule.isHidden()
    assert desk.preview.isHidden()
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
    # The 1 s background poll would replace the synthetic runtime with the real idle one.
    _quiesce_poll(client["window"], client["app"])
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
    assert studio.inspector.src_heading.text() in ("当前批次", "负责段落")
    assert studio.inspector.tgt_heading.text() in ("负责段落", "工位说明")
    assert studio.inspector.locate_btn.text() == "查看实时译文"
    assert "批次 3" in studio.inspector.src_body.text()
    assert "全书" not in studio.inspector.src_heading.text()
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
    assert "可生成" in stage._seats["deliver"].state.pill
    assert "已递交" not in stage.chief_tray.subtitle

    # P2: Clicking the wider right edge of the floating pill text also selects the seat!
    deliver_seat = stage._seats["deliver"]
    stage.select_seat("translate-0")
    pill_edge = deliver_seat._pill_rect.center()
    pill_edge.setX(deliver_seat._pill_rect.right() - 4)
    QTest.mouseClick(stage, Qt.MouseButton.LeftButton, pos=pill_edge.toPoint())
    assert stage.selected_seat_id() == "deliver"
    assert studio.inspector.locate_btn.text() == "前往生成交付"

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


def test_panorama_reading_and_direct_actions(client):
    b = _open(client, batch_plan={"concurrency": 4, "review_overlap_in_flight_cap": 2},
              findings=[{"finding_id": f"f{i}", "segment_index": i, "severity": "blocking",
                         "reason": "核对译名与上下文。" * 90, "resolved": False} for i in (2, 3)])
    window, app = client["window"], client["app"]
    studio = b.studio
    stage, inspector = studio.stage, studio.inspector
    window.resize(980, 720)
    stage.select_seat("review-1")
    app.processEvents()
    app.processEvents()
    seat = stage.selected_state()
    assert seat.review_id and seat.segment_index is not None
    assert inspector.translation.text() == b._rows_by_index[seat.segment_index].target
    assert inspector.status_chip.property("tone") == "warn"
    assert inspector.preview.verticalScrollBar().maximum() > 0
    for widget in (inspector.identity, inspector.actions, inspector.footer):
        assert not inspector.preview.geometry().intersects(widget.geometry())
    assert inspector.actions.geometry().bottom() < inspector.footer.y()
    assert stage.overview.isVisible()
    assert stage.overview.pages["translate"].percent == 50
    assert stage.overview.pages["review"].detail == "2 待核"
    assert stage.overview.pages["deliver"].detail == "2 项阻断"
    inspector.open_btn.click()
    assert b.current_page_id() == "review"
    assert b.review_panel.selected_item()["id"] == seat.review_id

    for page in ("deliver", "translate", "review"):
        studio.show_panorama()
        QTest.keyClick(stage.overview.pages[page], Qt.Key.Key_Return)
        assert b.current_page_id() == page and not studio.in_panorama()


def test_panorama_incremental_coverage_and_hidden_poll(client, monkeypatch):
    from dataclasses import replace
    from folith.qt.studios import desk

    b = _open(client)
    s = b.studio
    model = s.chapters.model()
    assert len(model.translated) == 6
    changed = replace(b._all_rows[9], target="新增译文")
    assert b.apply_delta(b.job_id, [changed], [9])
    assert len(model.translated) == 7
    assert s.stage.chief_tray.percent == 58
    assert model.totals == [7, 0, 0, 0, 5]
    s.enter_workbench(page="translate")
    with monkeypatch.context() as patch:
        def unexpected(*args):
            raise AssertionError("Hidden stage rebuilt on runtime update")

        patch.setattr(desk, "build_stage_projection", unexpected)
        b.apply_runtime({"status": "running", "progress_total": 12, "progress_completed": 7})
        b.show_saved_locally(8, "本地保存")
    s.show_panorama()
    assert s.stage.overview.pages["translate"].percent == 67
    assert s.stage.chief_tray.counts == [8, 0, 0, 0, 4]


def test_panorama_short_window_handoff_and_long_labels(client, monkeypatch):
    from dataclasses import replace

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(client, batch_plan={"concurrency": 4, "review_overlap_in_flight_cap": 2})
    window = client["window"]
    window.resize(980, 720)
    stage = b.studio.stage
    b._delivery_preview = {"snapshot": {"current": True}}
    b.studio._refresh_panorama()
    client["app"].processEvents()
    for i in range(4):
        seat = stage._seats[f"translate-{i}"]
        name = f"Übersetzer {i + 1}"
        seat.apply_state(replace(seat.state, title=name, pill=name))
        assert name in seat.accessibleName()
    for direction in (Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft):
        stage.setLayoutDirection(direction)
        client["app"].processEvents()
        labels = [stage._seats[f"translate-{i}"]._pill_rect for i in range(4)]
        assert all(not a.intersects(b) for a, b in zip(labels, labels[1:]))
        courier = stage._seats["deliver"]
        assert stage.childAt(courier.geometry().center()) is courier
        assert courier.geometry().bottom() < stage.chief_tray.y()
        assert stage.parcel.isVisible() and stage.parcel.isEnabled()
        assert stage.childAt(stage.parcel.geometry().center()) is stage.parcel
        assert not stage.parcel.geometry().intersects(stage.chief_tray.geometry())


def _apply_runtime_translation(b, *, in_flight, status="running"):
    b.apply_runtime({
        "status": status,
        "stage_id": "translation",
        "stage_progress": {"unit": "批次", "completed": 1, "total": 8,
                           "in_flight": list(in_flight)},
    })


def test_studio_six_translators_four_reviewers_and_overflow_badge(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(
        client,
        pipeline_config={"translation_concurrency": 8, "enable_review": True,
                         "max_review_in_flight": 4},
        translation_core_review_required=True,
        batch_plan={"concurrency": 8, "batch_size": 2,
                    "review_overlap_in_flight_cap": 4},
    )
    stage = b.studio.stage
    assert stage._trans_count == 6 and stage._rev_count == 4
    assert stage._overflow_badge == "折叠 2 席" and stage._overflow_seats == 2
    assert all(not stage._seats[f"translate-{i}"].isHidden() for i in range(6))
    assert all(not stage._seats[f"review-{i}"].isHidden() for i in range(4))
    _apply_runtime_translation(b, in_flight=(1, 2, 3, 4, 5, 6, 7, 8))
    assert all(stage._seats[f"translate-{i}"].state.activity == "working"
               for i in range(6))
    assert "8/8 路在途" in stage._zone_labels["translate"]
    client["window"].resize(980, 720)
    client["app"].processEvents()
    for role, prefix, count in (("translate", "译", 6), ("review", "审", 4)):
        for i in range(count):
            assert stage._seats[f"{role}-{i}"]._pill_text.startswith(prefix)
    for seat_id in ("translate-0", "review-3"):
        stage.select_seat(seat_id)
        visible = [seat._pill_rect for seat in stage._seats.values() if seat.isVisible()]
        for i, label in enumerate(visible):
            assert not any(label.intersects(other) for other in visible[i + 1:])
    assert "折叠 2 席" in stage.accessibleDescription()
    assert not stage.grab().isNull()
    stage.select_seat("translate-5")
    assert b.studio.inspector.title.fullText() == "译员 6"


def test_studio_three_states_pending_work_order_and_failure(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(client, batch_plan={"concurrency": 2},
              work_order={"status": "pending", "kind": "editorial_work_order"})
    stage = b.studio.stage
    archivist = stage._seats["details"].state
    terminologist = stage._seats["terms"].state
    assert archivist.activity == "needs_chief" and "待审批" in archivist.pill
    assert terminologist.activity == "needs_chief" and "待审批" in terminologist.pill
    assert "待审批" in stage.chief_tray.accessibleName()
    # Switching inspection target never clears another seat's pending bubble.
    stage.select_seat("translate-0")
    assert stage._seats["details"].state.activity == "needs_chief"
    assert "待审批" in stage._seats["terms"].state.pill
    b._delivery_preview = {"snapshot": {"current": True}}
    b.studio._refresh_panorama()
    assert stage._seats["deliver"].state.activity == "idle"
    assert "已送达" in stage._seats["deliver"].state.pill
    b._delivery_preview = {}
    b.apply_runtime({"status": "failed", "stage_id": "translation",
                     "stage_progress": {"unit": "批次", "in_flight": [1]},
                     "error": {"message": "模型连接失败"}})
    assert any(seat.state.activity == "needs_chief" and "失败" in seat.state.pill
               for seat in (stage._seats[f"translate-{i}"] for i in range(2)))
    assert stage._seats["deliver"].state.activity == "needs_chief"


def test_studio_shared_timer_runs_only_with_working_seats(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    b = _open(client, batch_plan={"concurrency": 2})
    stage = b.studio.stage
    assert not stage._timer.isActive()
    _apply_runtime_translation(b, in_flight=(1,))
    assert stage._seats["translate-0"].state.activity == "working"
    assert stage._seats["translate-1"].state.activity == "idle"
    assert stage._timer.isActive()
    _apply_runtime_translation(b, in_flight=(1,), status="paused")
    assert all(stage._seats[f"translate-{i}"].state.activity != "working"
               for i in range(2))
    assert not stage._timer.isActive()
    _apply_runtime_translation(b, in_flight=(1,))
    assert stage._timer.isActive()
    b.studio.enter_workbench()
    assert not stage._timer.isActive()


def test_studio_animation_timers_stop_when_window_hidden_or_closed(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    b = _open(client, batch_plan={"concurrency": 2})
    window, app = client["window"], client["app"]
    # This test injects a synthetic runtime and pumps events to deliver
    # hide/show/close.  Stop the 1 s workbench poll so a real disk runtime
    # cannot replace the injected working seats in between (OC-331).
    _quiesce_poll(window, app)
    stage = b.studio.stage
    _apply_runtime_translation(b, in_flight=(1,))
    app.processEvents()
    assert stage._timer.isActive()
    # Hiding the containing window pauses the shared stage animation timer.
    window.hide()
    app.processEvents()
    assert not stage._timer.isActive()
    window.show()
    app.processEvents()
    assert stage._timer.isActive()
    window.close()
    app.processEvents()
    assert not stage._timer.isActive()


def test_studio_member_animations_stop_when_window_hidden_or_closed(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    b = _open(client, batch_plan={"concurrency": 2})
    window, app = client["window"], client["app"]
    # Keep the periodic disk poll from racing the synthetic member animations.
    _quiesce_poll(window, app)
    desk = b.studio
    window.resize(1440, 900)
    desk.enter_workbench()
    app.processEvents()
    member = desk.members["translate"]
    assert member.isVisible()
    member.click()
    app.processEvents()
    assert member._motion.running("action") or member._motion.running("selection")
    window.hide()
    app.processEvents()
    assert not member._motion.running("action")
    assert not member._motion.running("selection")
    assert member._frame == 0
    window.show()
    app.processEvents()
    other = desk.members["review"]
    other.click()
    app.processEvents()
    assert other._motion.running("action") or other._motion.running("selection")
    window.close()
    app.processEvents()
    assert not other._motion.running("action")
    assert not other._motion.running("selection")
    assert other._frame == 0


def test_studio_reduced_motion_static_poses_and_delivery(client, monkeypatch):
    from folith.qt.studios.portrait import FRAME_COUNT

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(client, batch_plan={"concurrency": 2})
    stage = b.studio.stage
    _apply_runtime_translation(b, in_flight=(1,))
    assert not stage._timer.isActive()
    assert stage._seats["translate-0"].pose == ("work", FRAME_COUNT // 2)
    assert stage._seats["translate-1"].pose == ("rest", 0)
    b._delivery_preview = {"snapshot": {"current": True}}
    b.studio._refresh_panorama()
    assert stage._deliver_progress == 1.0
    assert stage.parcel.isVisible() and stage.parcel.isEnabled()
    assert stage.chief_tray.delivered is True
    assert "deliver" not in stage._trips
    assert not stage._timer.isActive()


def test_studio_keyboard_focus_order_and_screen_reader(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(
        client,
        batch_plan={"concurrency": 4, "review_overlap_in_flight_cap": 2},
        translation_core_review_required=True,
        findings=[{"finding_id": "f1", "segment_index": 5,
                   "severity": "blocking", "reason": "待核", "resolved": False}],
    )
    window, app = client["window"], client["app"]
    window.resize(1440, 873)
    app.processEvents()
    stage = b.studio.stage
    ordered = stage.focus_order()
    assert ordered[:6] == [stage._seats[sid] for sid in (
        "details", "terms", "translate-0", "translate-1",
        "translate-2", "translate-3")]
    assert all(widget.focusPolicy() != Qt.FocusPolicy.NoFocus for widget in ordered)
    first = ordered[0]
    first.setFocus()
    QTest.keyClick(first, Qt.Key.Key_Right)
    assert ordered[1].hasFocus()
    QTest.keyClick(ordered[1], Qt.Key.Key_Tab)
    assert ordered[2].hasFocus()
    translate = stage._seats["translate-0"]
    assert translate.state.title in translate.accessibleName()
    assert translate.state.progress_text in translate.accessibleName()
    assert translate.state.scope in translate.accessibleDescription()
    assert "第 6 段" in stage._seats["review-0"].state.pill
    assert "待核" in stage.chief_tray.accessibleDescription()
    assert "待核" in stage._seats["review-0"].accessibleName()
    # Arrow navigation mirrors in RTL.
    stage.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    first.setFocus()
    QTest.keyClick(first, Qt.Key.Key_Left)
    assert ordered[1].hasFocus()


def test_studio_reopen_delivered_task_does_not_replay_handoff(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    b = _open(client, batch_plan={"concurrency": 2})
    stage = b.studio.stage
    b._delivery_preview = {"snapshot": {"current": True}}
    b.studio._refresh_panorama()
    assert "deliver" in stage._trips
    # Reopening the task starts a fresh stage session but keeps the landed state.
    b.studio.open_task(True)
    b.studio._opening = False
    b.studio._refresh_panorama()
    assert not stage._trips
    assert stage.parcel.isVisible() and not stage.parcel.isEnabled() or stage._deliver_progress == 1.0
    assert stage._deliver_progress == 1.0


def test_studio_narrow_threshold_and_inspector_sink(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(client, batch_plan={"concurrency": 2})
    window, app = client["window"], client["app"]
    stage, inspector = b.studio.stage, b.studio.inspector
    window.resize(1024, 820)
    app.processEvents()
    app.processEvents()
    assert inspector.x() > stage.x()
    window.resize(980, 820)
    app.processEvents()
    app.processEvents()
    assert inspector.y() >= stage.geometry().bottom()


def test_studio_inspector_shows_latest_committed_segment(client, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(client, batch_plan={"concurrency": 2, "batch_size": 2})
    _apply_runtime_translation(b, in_flight=(1,))
    app = client["app"]
    app.processEvents()
    stage = b.studio.stage
    stage.select_seat("translate-0")
    state = stage._seats["translate-0"].state
    assert state.sample_source and state.sample_target
    assert state.sample_source != "—" and state.sample_target != "—"


def test_role_event_seats_and_inspector_show_real_basis(client, monkeypatch):
    from folith import role_events

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(client, batch_plan={"concurrency": 2, "review_overlap_in_flight_cap": 2})
    row = b._rows_by_index[3]
    translator_event = role_events.RoleEvent(
        event_id="ev-translate-2", job_id=b.job_id, attempt=1,
        operation="translation_generation", role="translator", stage="translate",
        batch=2, section_id="ch2", segment_ids=(3,), status="running",
    )
    reviewer_event = role_events.RoleEvent(
        event_id="ev-review-2", job_id=b.job_id, attempt=1,
        operation="review", role="reviewer", stage="review",
        batch=2, section_id="ch2", segment_ids=(3,),
        status="needs_review", reason="称谓待核",
    )
    b._models["role_events"] = (translator_event, reviewer_event)
    b.studio._refresh_panorama()
    client["app"].processEvents()
    stage, inspector = b.studio.stage, b.studio.inspector

    stage.select_seat("translate-0")
    client["app"].processEvents()
    seat = stage._seats["translate-0"].state
    assert seat.activity == "working"
    assert seat.progress_text == "处理批次 #2"
    assert seat.role_event["event_id"] == "ev-translate-2"
    assert seat.role_event["batch"] == 2 and seat.role_event["section_id"] == "ch2"
    assert seat.event_basis
    assert "2" in inspector.src_heading.text() and "ch2" in inspector.src_heading.text()
    assert inspector.src_body.text() == row.source
    assert inspector.tgt_body.text() == row.target
    assert inspector.event_body.isVisible()
    assert "ch2" in inspector.event_body.text() and "批次 2" in inspector.event_body.text()

    stage.select_seat("review-0")
    client["app"].processEvents()
    review_seat = stage._seats["review-0"].state
    assert review_seat.activity == "needs_chief"
    assert review_seat.role_event["event_id"] == "ev-review-2"
    assert review_seat.event_basis
    assert inspector.tgt_heading.text() == "问题依据"
    assert inspector.tgt_body.text() == "称谓待核"
    assert "称谓待核" in inspector.event_body.text()

    # A role event only proves what it carries; missing scopes stay empty.
    minimal = role_events.RoleEvent(
        event_id="ev-minimal", job_id=b.job_id, role="translator",
        status="running",
    )
    b._models["role_events"] = (minimal,)
    b.studio._refresh_panorama()
    client["app"].processEvents()
    state = stage._seats["translate-0"].state
    assert state.role_event["batch"] is None
    assert state.role_event["segment_ids"] == []
    assert state.role_event["reason"] is None


def test_delivery_handoff_waits_for_persisted_state_timer_and_narrow_window(
        client, monkeypatch):
    from PySide6.QtCore import QTimer
    from folith.qt.studios.scene import (
        DELIVERY_HANDOFF_FRAMES, DELIVERY_PLACE_FRAMES,
        DELIVERY_TRAVEL_FRAMES)

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    b = _open(client, batch_plan={"concurrency": 2})
    window, app = client["window"], client["app"]
    window.resize(980, 720)
    app.processEvents()
    stage = b.studio.stage
    courier = stage._seats["deliver"]
    home = courier.geometry()
    tick = 100
    monkeypatch.setattr(stage, "_tick", lambda: tick)

    # Preflight ready is not persisted delivery: no animation may start.
    b._delivery_preview = {
        "can_deliver": True,
        "snapshot": {"current": False},
        "blocking_count": 0,
    }
    b.studio._refresh_panorama()
    assert "deliver" not in stage._trips
    assert not stage._timer.isActive()
    assert not stage.parcel.isVisible()
    assert stage._deliver_progress == 0.0

    def step(frames):
        nonlocal tick
        tick += frames
        stage._advance_tick()

    b._delivery_preview = {
        "can_deliver": False,
        "snapshot": {"current": True},
    }
    b.studio._refresh_panorama()
    journey = stage._trips["deliver"]
    assert journey.duration == DELIVERY_HANDOFF_FRAMES == 21
    assert round(journey.handoff_ms) == 700
    assert stage._timer.isActive()
    assert courier.pose[0] == "carry" and stage.parcel.isVisible()
    step(DELIVERY_TRAVEL_FRAMES // 2)
    assert courier.geometry() != home
    step(journey.travel + DELIVERY_PLACE_FRAMES // 2 - journey.elapsed)
    assert .3 < stage._deliver_progress < .7
    step(journey.duration - journey.elapsed)
    assert "deliver" not in stage._trips
    assert not stage._timer.isActive()
    assert all(not timer.isActive() for timer in stage.findChildren(QTimer))
    assert stage._deliver_progress == 1.0
    assert stage.parcel.isVisible() and stage.parcel.isEnabled()
    assert courier.geometry() == home and courier.pose == ("rest", 0)
    assert stage.parcel.geometry().right() <= stage.width()
    assert stage.chief_tray.geometry().right() <= stage.width()
    assert not stage.parcel.geometry().intersects(stage.chief_tray.geometry())


def test_studio_panorama_save_updates_review_facts_without_rebuilding_list(client, monkeypatch):
    from qt_save_edit_background_1009_test import _settle_save

    window, app = client["window"], client["app"]
    b = _open(client, findings=[{
        "finding_id": "f1", "segment_index": 2, "severity": "blocking",
        "reason": "待核问题", "resolved": False,
    }])
    desk = b.studio
    panel = b.review_panel
    assert desk.in_panorama()
    app.processEvents()
    assert panel._is_page_active() is False

    calls = {"apply": 0, "rebuild": 0}
    real_apply, real_rebuild = panel.apply, panel._rebuild_list

    def spy_apply(view, **kwargs):
        calls["apply"] += 1
        return real_apply(view, **kwargs)

    def spy_rebuild():
        calls["rebuild"] += 1
        return real_rebuild()

    monkeypatch.setattr(panel, "apply", spy_apply)
    monkeypatch.setattr(panel, "_rebuild_list", spy_rebuild)
    b.select_segment(2)
    b.set_editor_text_for_test("第 3 段人工修改。")
    window.submit_edit(2)
    window.flush_edits_now()
    _settle_save(window, app)

    assert desk.in_panorama() and panel._is_page_active() is False
    assert calls["apply"] >= 1
    assert calls["rebuild"] == 0
    assert panel._list_dirty is True
    state = client["core"].load_job_state(b.job_id)
    full = client["adapter"].review_queue(b.job_id, state)
    view = panel.view()
    assert view["queue_counts"] == full["queue_counts"]
    assert view["filter_counts"] == full["filter_counts"]


def test_studio_inspector_event_basis_hides_internal_names_and_host_paths():
    from folith import role_events
    from folith.qt.studios.stage_adapter import _event_basis_text

    host_path = "/" + "Users/alice/private/novel.docx"
    event = role_events.RoleEvent(
        event_id="ev-private", job_id="job-x", operation="translation_generation",
        role="translator", stage="translate", batch=2, section_id="ch2",
        status="failed", handoff_from="translator", handoff_to="reviewer",
        reason="cannot read " + host_path,
        artifacts=({"kind": "journal_record", "ref": "journal:1",
                    "path": host_path},),
    )
    text = _event_basis_text(event)
    for internal in ("translation_generation", "translator", "reviewer",
                     "journal_record", "journal:1"):
        assert internal not in text
    assert "/" + "Users/alice" not in text and "alice" not in text
    assert "novel.docx" in text or "已记录产物" in text
    assert "<external>" not in text and "~/" not in text
    assert "章节 ch2" in text and "批次 2" in text
    assert "已记录产物" in text


def test_studio_delivery_role_event_is_readable_and_keeps_only_the_filename():
    from pathlib import Path

    from folith import role_events
    from folith.qt import i18n
    from folith.qt.studios.stage_adapter import _event_basis_text

    home = Path.home()
    host_path = str(home / "private" / "novel.docx")
    event = role_events.RoleEvent(
        event_id="ev-delivery-readable", job_id="job-x",
        operation="delivery_snapshot", role="deliverer", stage="deliver",
        status="completed", handoff_from="deliverer", handoff_to="reviewer",
        reason="cannot read " + host_path,
        artifacts=({"kind": "delivery_manifest", "path": host_path},),
    )
    previous = i18n.language()
    try:
        for code in ("zh-CN", "en", "es", "fr", "ru"):
            i18n.set_language(code)
            text = _event_basis_text(event)
            for internal in ("delivery_snapshot", "deliverer", "reviewer"):
                assert internal not in text, (code, text)
            assert home.name not in text and str(home) not in text, (code, text)
            assert "<external>" not in text and "~/" not in text, (code, text)
            assert "novel.docx" in text, (code, text)
            assert i18n.tr("交付") in text, (code, text)
            assert i18n.tr("已记录产物") in text, (code, text)
    finally:
        i18n.set_language(previous)


def test_the_seven_sidebar_labels_are_translated_in_all_seven_catalogs():
    import json
    import re

    from folith.qt import i18n

    keys = ("最近审校", "最近落盘", "最近交付", "已落盘译文",
            "交付依据", "问题依据", "最近角色事件")
    cjk = re.compile(r"[\u4e00-\u9fff]")
    for code, _label in i18n.available_languages():
        catalog = json.loads(i18n.catalog_path("qt", code).read_text(encoding="utf-8"))
        for key in keys:
            assert key in catalog, (code, key)
            if code != "zh-CN":
                assert catalog[key] and catalog[key] != key, (code, key)
                assert not cjk.search(catalog[key]), (code, key, catalog[key])


@pytest.mark.parametrize(("code", "title", "scope"), [
    ("ru", "Переводчик 1", "Партия 1"),
    ("es", "Traductor 1", "Lote 1"),
])
def test_narrow_studio_inspector_title_and_scope_fit_at_924(
        client, code, title, scope):
    from PySide6.QtGui import QFontMetrics

    from folith.qt import i18n

    previous = i18n.language()
    try:
        i18n.set_language(code)
        b = _open(
            client,
            batch_plan={"concurrency": 2, "review_overlap_in_flight_cap": 2},
            translation_core_review_required=True,
        )
        _quiesce_poll(client["window"], client["app"])
        _apply_runtime_translation(b, in_flight=(1,))
        client["window"].resize(924, 760)
        client["app"].processEvents()
        QTest.qWait(80)
        client["app"].processEvents()
        b.studio.stage.select_seat("translate-0")
        client["app"].processEvents()
        QTest.qWait(30)
        client["app"].processEvents()
        inspector = b.studio.inspector
        assert inspector.title.fullText() == title
        assert inspector.scope.fullText() == scope
        for label in (inspector.title, inspector.scope):
            width = label.width()
            assert width > 0
            metrics = QFontMetrics(label.font())
            text_width = metrics.horizontalAdvance(label.fullText())
            assert metrics.elidedText(
                label.fullText(), Qt.TextElideMode.ElideRight, width
            ) == label.fullText()
            assert text_width / width <= _ROOM_SHARE, (
                code, label.fullText(), text_width, width, text_width / width)
    finally:
        i18n.set_language(previous)


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "ru", "ar", "fr", "de"])
def test_inspector_titles_fit_all_roles_in_every_locale_at_1440_and_924(
        client, code):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFontMetrics

    from folith.qt import i18n

    previous = i18n.language()
    try:
        i18n.set_language(code)
        b = _open(
            client,
            batch_plan={"concurrency": 2, "review_overlap_in_flight_cap": 2},
            translation_core_review_required=True,
        )
        window, app = client["window"], client["app"]
        _quiesce_poll(window, app)
        _apply_runtime_translation(b, in_flight=(1,))
        for width in (1440, 924):
            window.resize(width, 760)
            app.processEvents()
            QTest.qWait(80)
            app.processEvents()
            stage, inspector = b.studio.stage, b.studio.inspector
            for seat_id in list(stage._seat_order):
                stage.select_seat(seat_id)
                app.processEvents()
                QTest.qWait(30)
                app.processEvents()
                label = inspector.title
                expected = stage._seats[seat_id].state.title
                assert label.fullText() == expected
                room = label.width()
                assert room > 0
                metrics = QFontMetrics(label.font())
                lines = label.text().splitlines()
                assert 1 <= len(lines) <= 2, (code, width, seat_id, label.fullText())
                # A long compound may break inside the word on the second line.
                assert "".join(lines).replace(" ", "") == label.fullText().replace(" ", ""), (
                    code, width, seat_id, label.fullText(), lines)
                if len(lines) == 1:
                    text_width = metrics.horizontalAdvance(label.fullText())
                    assert metrics.elidedText(
                        label.fullText(), Qt.TextElideMode.ElideRight, room
                    ) == label.fullText(), (code, width, seat_id, label.fullText(), room)
                    assert text_width / room <= _ROOM_SHARE, (
                        code, width, seat_id, label.fullText(), text_width, room,
                        text_width / room)
                else:
                    for line in lines:
                        line_width = metrics.horizontalAdvance(line)
                        assert metrics.elidedText(
                            line, Qt.TextElideMode.ElideRight, room
                        ) == line, (code, width, seat_id, line, room)
                        assert line_width <= room, (
                            code, width, seat_id, line, line_width, room)
    finally:
        i18n.set_language(previous)


def test_english_reviewer_seats_keep_full_labels_at_1440(client):
    from folith.qt import i18n

    previous = i18n.language()
    try:
        i18n.set_language("en")
        b = _open(
            client,
            batch_plan={"concurrency": 2, "review_overlap_in_flight_cap": 2},
            translation_core_review_required=True,
        )
        window, app = client["window"], client["app"]
        _quiesce_poll(window, app)
        _apply_runtime_translation(b, in_flight=(1,))
        window.resize(1440, 900)
        app.processEvents()
        QTest.qWait(80)
        app.processEvents()
        inspector = b.studio.inspector
        assert inspector.width() <= 328
        stage = b.studio.stage
        for seat_id, expected in (("review-0", "Reviewer 1"),
                                  ("review-1", "Reviewer 2")):
            seat = stage._seats[seat_id]
            assert seat.state.title == expected
            if sys.platform == "darwin":  # wider fonts elsewhere may abbreviate
                assert seat._pill_text.startswith(expected), (seat_id, seat._pill_text)
    finally:
        i18n.set_language(previous)


def test_studio_inspector_role_event_reason_and_sample_hide_host_paths(client, monkeypatch):
    from folith import role_events

    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    b = _open(client, translation_core_review_required=True)
    host_path = "/" + "Users/alice/private/novel.docx"
    event = role_events.RoleEvent(
        event_id="ev-private-sample", job_id=b.job_id, attempt=1,
        operation="translation_generation", role="translator", stage="translate",
        batch=2, section_id="ch2", status="failed",
        handoff_from="translator", handoff_to="reviewer",
        reason="cannot read " + host_path,
        artifacts=({"kind": "journal_record", "ref": "journal:1",
                    "path": host_path},),
    )
    b._models["role_events"] = (event,)
    b.studio._refresh_panorama()
    client["app"].processEvents()
    stage, inspector = b.studio.stage, b.studio.inspector
    stage.select_seat("translate-0")
    client["app"].processEvents()
    shown = "\n".join((
        inspector.title.fullText(), inspector.scope.text(),
        inspector.src_heading.text(), inspector.src_body.text(),
        inspector.tgt_heading.text(), inspector.tgt_body.text(),
        inspector.event_heading.text(), inspector.event_body.text(),
    ))
    assert "/" + "Users/alice" not in shown and "alice" not in shown
    assert "translation_generation" not in shown
    assert "translator" not in shown and "reviewer" not in shown
    assert "已记录产物" in shown


def test_studio_delivery_uses_review_failed_reason_instead_of_zero_blockers(client):
    b = _open(
        client,
        translation_core_review_required=True,
        review_evidence=[{
            "phase": "formal_review", "review_event_id": "ev-review-failed",
            "segment_ids": [0], "decision": "failed",
            "completion_receipt": {"status": "failed"},
        }],
    )
    studio = b.studio
    deliver = studio.stage._seats["deliver"].state
    assert "0 项阻断" not in deliver.pill
    assert "0 项阻断" not in deliver.progress_text
    assert "未完成" in deliver.pill
    overview = studio.stage.overview.pages["deliver"]
    assert "0 项阻断" not in overview.detail
    assert "未完成" in overview.detail


def test_studio_translator_progress_uses_full_book_segments_not_batches(client):
    pairs = [{"source": f"s{i}", "target": f"t{i}" if i < 6 else "",
              "reviewed": False, "segment_uid": f"u{i}"} for i in range(12)]
    b = _open(client, pairs=pairs)
    b.apply_runtime({
        "status": "running", "stage_id": "translation",
        "stage_progress": {"unit": "批次", "completed": 1, "total": 1,
                           "in_flight": [1]},
        "progress_total": 12, "progress_completed": 6,
    })
    client["app"].processEvents()
    stage = b.studio.stage
    scope = stage._seats["translate-0"].state.scope
    assert "批次 1" in scope
    assert "1/1 批次" not in scope
    assert stage.overview.pages["translate"].detail == "6/12 段"
    assert stage.overview.pages["translate"].percent == 50


def test_studio_right_sidebar_strings_are_translated_in_all_locales():
    import json
    import re
    from folith.qt import i18n

    keys = (
        "最近角色事件", "最近落盘", "已落盘译文", "最近审校", "问题依据",
        "最近交付", "交付依据", "章节 {c}", "批次 {b}", "交接 {a} → {b}",
        "已取消", "已停滞", "已记录产物",
    )
    cjk = re.compile(r"[\u4e00-\u9fff]")
    for code, _label in i18n.available_languages():
        catalog = json.loads(i18n.catalog_path("qt", code).read_text(encoding="utf-8"))
        for key in keys:
            assert key in catalog, (code, key)
            if code != "zh-CN":
                assert catalog[key] != key, (code, key)
                assert not cjk.search(catalog[key]), (code, key, catalog[key])
    from folith import role_events
    from folith.qt.studios.stage_adapter import _event_basis_text

    previous = i18n.language()
    try:
        i18n.set_language("en")
        event = role_events.RoleEvent(
            event_id="ev-en", job_id="job-x", operation="translation_generation",
            role="translator", stage="translate", batch=2, section_id="ch2",
            status="completed", handoff_from="translator", handoff_to="reviewer")
        text = _event_basis_text(event)
        assert not cjk.search(text)
        assert "Chapter ch2" in text and "Batch 2" in text
        assert "Handoff Translator → Reviewer" in text or "Handoff" in text
    finally:
        i18n.set_language(previous)


@pytest.mark.parametrize("code", ["en", "es", "ru", "ar", "fr", "de"])
def test_panorama_shows_no_chinese_outside_book_content(client, code):
    from folith.qt import i18n

    previous = i18n.language()
    try:
        i18n.set_language(code)
        pairs = [{"source": f"s{i}", "target": f"t{i}" if i < 6 else "",
                  "reviewed": False, "segment_uid": f"u{i}"} for i in range(12)]
        b = _open(client, pairs=pairs, review_evidence=[{
            "phase": "formal_review", "review_event_id": "ev-failed",
            "segment_ids": [0], "decision": "failed",
            "completion_receipt": {"status": "failed"}}])
        b.apply_runtime({
            "status": "running", "stage_id": "translation",
            "progress_total": 12, "progress_completed": 6,
        })
        client["app"].processEvents()
        stage = b.studio.stage
        book = (b.title_label.text(),) + tuple(
            str(job) for job in (b.job_id,))
        shown = []
        for seat in stage._seats.values():
            state = seat.state
            shown += [state.title, state.pill, state.progress_text, state.scope,
                      state.target_heading, state.source_heading,
                      state.primary_cta, state.sample_target]
        for text in shown:
            for name in book:
                text = str(text or "").replace(name, "")
            assert not re.search(r"[\u4e00-\u9fff]", text), (code, text)
    finally:
        i18n.set_language(previous)


@pytest.mark.parametrize("kind", ["terms_pending", "review_needed", "delivery_blocked"])
def test_projection_hints_are_translated_at_display(kind):
    from folith.qt import i18n
    from folith.qt.studios.stage_adapter import _hint_value

    class Seat:
        hint_text = {"terms_pending": "待确认", "review_needed": "待核",
                     "delivery_blocked": "交付阻断"}[kind]

    previous = i18n.language()
    try:
        for code in ("en", "es", "ru", "ar", "fr", "de"):
            i18n.set_language(code)
            assert not re.search(r"[\u4e00-\u9fff]", _hint_value(Seat()))
    finally:
        i18n.set_language(previous)


@pytest.mark.parametrize("code", ["es", "fr", "ru", "ar", "de"])
def test_studio_overview_review_zone_and_inspector_cta_are_not_elided(client, code):
    from PySide6.QtGui import QFont, QFontMetrics
    from PySide6.QtWidgets import QPushButton

    from folith.qt import i18n, theme

    previous = i18n.language()
    try:
        i18n.set_language(code)
        b = _open(
            client,
            batch_plan={"concurrency": 2, "review_overlap_in_flight_cap": 2},
            translation_core_review_required=True,
        )
        _quiesce_poll(client["window"], client["app"])
        _apply_runtime_translation(b, in_flight=(1,))
        client["window"].resize(924, 760)
        client["app"].processEvents()
        QTest.qWait(80)
        client["app"].processEvents()

        stage = b.studio.stage
        overview = stage.overview.pages["review"]
        assert overview.heading == i18n.tr("审校工区 · {n} 路并行", n=2)
        heading_font = QFont(overview.font())
        heading_font.setPixelSize(theme.FONT_SIZES["label"])
        heading_font.setWeight(QFont.Weight.Medium)
        lead = 65 if overview.percent is not None else 50
        room = max(0, overview.width() - lead - 30)
        heading_metrics = QFontMetrics(heading_font)
        assert heading_metrics.elidedText(
            overview.heading, Qt.TextElideMode.ElideRight, int(room)
        ) == overview.heading

        stage.select_seat("translate-0")
        client["app"].processEvents()
        QTest.qWait(30)
        client["app"].processEvents()
        cta = b.studio.inspector.locate_btn
        assert cta.isVisible()
        assert cta.text() == i18n.tr("查看实时译文")
        assert QPushButton.text(cta) == cta.text()
    finally:
        i18n.set_language(previous)


def test_studio_inspector_follows_selected_member_without_stale_or_global_progress(client):
    """UI-09: 顶部概览呈现全局进度，工位详情仅展示选中成员自己的模型、批次、段落与状态。"""
    from folith import role_events

    b = _open(
        client,
        translation_core_review_required=True,
        batch_plan={"concurrency": 2, "review_overlap_in_flight_cap": 2},
        pipeline_config={
            "translator": {"provider": "OpenAI", "model": "gpt-5-mini"},
            "reviewer": {"provider": "Anthropic", "model": "claude-sonnet-4-5"},
        },
        findings=[{
            "finding_id": "f1", "segment_index": 5, "severity": "blocking",
            "reason": "请核对译名", "resolved": False,
        }],
    )
    _quiesce_poll(client["window"], client["app"])
    stage, inspector = b.studio.stage, b.studio.inspector

    # 1. 全局进度在顶部概览条；待机译员工位不重复全书 6/12 段。
    assert stage.overview.pages["translate"].detail == "6/12 段"
    assert stage.overview.pages["review"].detail == "待审校 6 段"
    assert stage.overview.pages["deliver"].detail == "1 项阻断"

    # 放入一条已结束的历史角色事件，验证待机与暂停态都不沿用过时段落。
    stale_event = role_events.RoleEvent(
        event_id="ev-stale-1", job_id=b.job_id, attempt=1,
        operation="translation_generation", role="translator", stage="translate",
        batch=1, section_id="ch1", segment_ids=(0,), status="completed",
    )
    b._models["role_events"] = (stale_event,)
    b.studio._refresh_panorama()
    stage.select_seat("translate-0")
    client["app"].processEvents()
    assert inspector.connection.text() == "OpenAI · gpt-5-mini"
    assert "6/12" not in inspector.scope.text()
    assert "6/12" not in inspector.src_body.text()
    assert inspector.src_body.text() == "—"
    assert not inspector.event_body.isVisible()

    # 2. 暂停态：状态明确为已暂停，不沿用旧批次或旧段落。
    b.apply_runtime({
        "status": "paused",
        "stage_id": "translation",
        "stage_progress": {"unit": "批次", "completed": 1, "total": 4, "in_flight": [2]},
    })
    client["app"].processEvents()
    stage.select_seat("translate-0")
    client["app"].processEvents()
    assert inspector.status_chip.text() == "已暂停"
    assert inspector.src_body.text() == "—"
    assert "6/12" not in inspector.scope.text()

    # 3. 切换审校员：模型、段落、原因立即跟随审校员，不混入全局队列总数。
    stage.select_seat("review-0")
    client["app"].processEvents()
    assert inspector.connection.text() == "Anthropic · claude-sonnet-4-5"
    assert "第 6 段" in inspector.scope.text()
    assert "必须处理" not in inspector.scope.text()
    assert inspector.tgt_body.text() == "请核对译名"

    # 4. 运行态：译员显示自己的批次与状态，而非全局进度。
    b.apply_runtime({
        "status": "running",
        "stage_id": "translation",
        "stage_progress": {"unit": "批次", "completed": 1, "total": 4, "in_flight": [2]},
    })
    client["app"].processEvents()
    stage.select_seat("translate-0")
    client["app"].processEvents()
    assert "批次 2" in inspector.scope.text()
    assert "6/12" not in inspector.scope.text()
    assert "6/12" not in inspector.src_body.text()
