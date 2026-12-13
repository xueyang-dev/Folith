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
