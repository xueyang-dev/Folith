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
    translate = desk.members["translate"]
    review = desk.members["review"]
    assert not review.fraction and "未启用" in review.accessibleDescription()
    for width, height in ((1440, 112), (1180, 104), (980, 76)):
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
    window = client["window"]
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
    assert s.rail.isVisible() and 220 <= s.rail.width() <= 240
    assert 296 <= s.editorial.width() <= 320
    s.collapse(True)
    assert s.rail.isHidden() and s.expand.isVisible()
    s.expand.click()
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
    from folith.qt.studios.portrait import ROLES, portrait

    for role in ROLES:
        light = portrait(role, 68, 2, "light")
        dark = portrait(role, 68, 2, "dark")
        assert not light.isNull() and not dark.isNull()
        assert light.devicePixelRatio() == 2 and dark.devicePixelRatio() == 2
        assert light.toImage() != dark.toImage()
    # Review mascot keeps both eyes unobstructed in both light and dark modes.
    for mode in ("light", "dark"):
        review = portrait("review", 68, 2, mode).toImage()
        # Eye centers in 160x136 viewBox: (62, 61.5) and (86, 60.5) -> scaled by 1.0 (68 * 2 / 136 = 1.0).
        assert review.pixelColor(62, 61).lightness() < 60
        assert review.pixelColor(86, 60).lightness() < 60
        # Bright paper between the two eyes.
        assert review.pixelColor(74, 58).lightness() > 210


def test_editorial_desk_links_dividers_and_distinct_toolbar_icons(client):
    b = _open(client, findings=[
        {"finding_id": "f1", "segment_index": 2, "severity": "blocking",
         "reason": "请核对本章中的称谓。", "resolved": False},
    ])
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
