"""OC-397: rework checks for the hidden-review save stall fix."""
from __future__ import annotations

import threading

from PySide6.QtCore import QEvent, QObject, Qt

from qt_client_window_test import _pump, client, qt_app  # noqa: F401
from qt_save_edit_background_1009_test import _open, _seed_job, _settle_save


def _seed_blank_job(env, paragraphs, *, blank_index: int = 1):
    job_id = _seed_job(env, paragraphs)
    core = env["core"]

    def blank(state):
        state["pairs"][blank_index]["target"] = ""

    core.mutate_job_state(job_id, blank)
    return job_id


def _saved(workbench, row: int) -> bool:
    said = workbench._segment_model.index(row, 0).data(
        Qt.ItemDataRole.AccessibleDescriptionRole)
    return "人工修改" in said and "正在保存…" not in said


def test_long_save_failure_text_is_complete_and_red(client):  # noqa: F811
    from folith.qt import _workbench_save_projection as projection, workbench_footer

    job_id = _seed_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    message = "保存失败：没有权限写入任务文件夹，磁盘可能已满，请检查后重试"
    projection.set_save_status(workbench, message)
    label = workbench.save_state_label
    assert isinstance(label, workbench_footer.FooterText)
    assert label.text() == message
    assert label.sizeHint().width() >= label.fontMetrics().horizontalAdvance(message)
    assert label.property("tone") == "error"
    assert label.tone() == "library-danger"
    assert label.minimumWidth() != label.maximumWidth(), "status must not be pinned narrow"
    projection.set_save_status(workbench, "")
    assert label.text() == "已保存" and label.property("tone") == ""


def test_first_translation_save_enables_analyze_immediately(client, monkeypatch):  # noqa: F811
    core, app = client["core"], client["app"]
    job_id = _seed_blank_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    requested = []
    monkeypatch.setattr(window, "_request_save_projection", lambda *a, **k: requested.append(True))
    monkeypatch.setattr(window, "_offer_repetitions", lambda *a, **k: None)

    workbench.select_segment(1)
    app.processEvents()
    assert not workbench.analyze_button.isEnabled()
    workbench.set_editor_text_for_test("第一次填的译文。")
    window.submit_edit(1)
    window.flush_edits_now()
    assert _pump(app, 20, lambda: not window.edits_pending())
    assert requested, "save completion should request the background projection"
    assert workbench.analyze_button.isEnabled()
    assert workbench.analyze_button.text() == "点评"
    assert workbench._rows_by_index[1].target == "第一次填的译文。"
    assert core.load_job_state(job_id)["pairs"][1]["target"] == "第一次填的译文。"


def test_background_projection_starts_after_save_callback_and_repaint(client, monkeypatch):  # noqa: F811
    adapter, app = client["adapter"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    gui = threading.get_ident()

    class _PaintOrder(QObject):
        callback_done = False
        painted = False

        def eventFilter(self, _watched, event):  # noqa: N802 - Qt naming
            if self.callback_done and event.type() == QEvent.Type.Paint:
                self.painted = True
            return False

    order = _PaintOrder()
    app.installEventFilter(order)
    try:
        original_update = window._update_save_status

        def spy_update(*args, **kwargs):
            result = original_update(*args, **kwargs)
            if kwargs.get("saved_index") is not None:
                order.callback_done = True
            return result

        monkeypatch.setattr(window, "_update_save_status", spy_update)
        worker_calls = []
        real_models = adapter.workbench_models

        def spy_models(*args, **kwargs):
            if threading.get_ident() != gui:
                worker_calls.append((order.callback_done, order.painted))
            return real_models(*args, **kwargs)

        monkeypatch.setattr(adapter, "workbench_models", spy_models)
        monkeypatch.setattr(window, "_offer_repetitions", lambda *a, **k: None)

        workbench.select_segment(1)
        app.processEvents()
        workbench.set_editor_text_for_test("先让保存回调完成并重绘。")
        window.submit_edit(1)
        window.flush_edits_now()
        _settle_save(window, app)
    finally:
        app.removeEventFilter(order)
    assert worker_calls, "the save projection worker should have started"
    assert worker_calls[0] == (True, True), (
        "the background projection must start only after the save callback "
        "returned and the post-save UI painted")


def test_rapid_second_save_wins_and_saved_highlight_disappears(client, monkeypatch):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    entered, release = threading.Event(), threading.Event()
    calls: list[str] = []
    real_submit = adapter.submit_edit

    def slow_submit(job, index, text, **kwargs):
        calls.append(text)
        if len(calls) == 1:
            entered.set()
            assert release.wait(15)
        return real_submit(job, index, text, **kwargs)

    monkeypatch.setattr(adapter, "submit_edit", slow_submit)
    monkeypatch.setattr(window, "_offer_repetitions", lambda *a, **k: None)
    workbench.select_segment(0)
    app.processEvents()
    workbench.set_editor_text_for_test("第一次提交")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 15, entered.is_set)

    workbench.set_editor_text_for_test("第二次提交")
    window.submit_edit(0)
    window.flush_edits_now()
    assert calls == ["第一次提交"], "the second save must wait for the first"
    release.set()
    assert _pump(app, 20, lambda: not window.edits_pending())
    assert 0 in workbench.row_delegate.saved

    _settle_save(window, app)
    state = core.load_job_state(job_id)
    assert state["pairs"][0]["target"] == "第二次提交"
    assert workbench._rows_by_index[0].target == "第二次提交"
    assert workbench.target_edit.toPlainText() == "第二次提交"
    assert workbench._rows_by_index[0].status == "人工修改"
    assert _saved(workbench, 0)
    assert "人工修改" in workbench.segment_status.text()
    assert "正在保存" not in workbench.segment_status.text()
    assert "正在保存" not in workbench.save_state_label.text()
    assert "已保存" in workbench.save_state_label.text() or "已保存" in (
        workbench.inline_editor.state_label.text())
    assert _pump(app, 5, lambda: 0 not in workbench.row_delegate.saved), (
        "the saved-row highlight must disappear")
