"""OC-271 / #1009: save status is honest, non-blocking and failures keep input."""
from __future__ import annotations

import threading
import time

from qt_client_window_test import _pump, client, qt_app  # noqa: F401
from qt_save_edit_background_1009_test import _seed_job
from folith.qt.selftest import open_job_and_wait


def _open(client, job_id: str):  # noqa: F811
    window, app = client["window"], client["app"]
    open_job_and_wait(window, job_id)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        app.processEvents()
        if (not window._state_load_in_flight
                and window._cached_models is not None
                and not getattr(window, "_save_projection_in_flight", False)):
            break
        time.sleep(0.005)
    window.timer.stop()
    return window.workbench


def _settle_save(window, app, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if (not window.edits_pending()
                and not window._state_load_in_flight
                and not getattr(window, "_save_projection_in_flight", False)
                and getattr(window, "_save_projection_pending", None) is None):
            app.processEvents()
            return
        time.sleep(0.005)
    raise AssertionError("save did not settle")


def test_save_shows_saving_until_durable_and_allows_editing_next_segment(client, monkeypatch):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。", "丙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    gui = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    real_submit = adapter.submit_edit
    calls: list[tuple[int, str, int]] = []

    def slow_submit(job, index, text, **kwargs):
        calls.append((index, text, threading.get_ident()))
        if len(calls) == 1:
            entered.set()
            assert release.wait(15)
        return real_submit(job, index, text, **kwargs)

    monkeypatch.setattr(adapter, "submit_edit", slow_submit)
    monkeypatch.setattr(window, "_offer_repetitions", lambda *a, **k: None)

    workbench.select_segment(0)
    workbench.set_editor_text_for_test("甲的人工修改。")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 20, entered.is_set)

    # Saving is visible, but nothing claims the write is complete yet.
    assert "正在保存" in workbench.run_status.line.text()
    assert workbench.inline_editor.state_label.text() == "正在保存…"
    assert "✓" not in workbench.segment_row_text(0, 0)
    assert not workbench.row_delegate.saved

    # The UI stays usable: browse and edit the next segment while the first
    # write is still in flight.
    assert workbench.select_segment(1)
    workbench.set_editor_text_for_test("乙的下一段修改。")
    assert workbench.target_edit.toPlainText() == "乙的下一段修改。"
    window.submit_edit(1)
    window.flush_edits_now()
    assert [item[0] for item in calls] == [0], "second save must wait for the first"

    release.set()
    _settle_save(window, app)

    assert [item[0] for item in calls] == [0, 1]
    assert [item[1] for item in calls] == ["甲的人工修改。", "乙的下一段修改。"]
    assert all(item[2] != gui for item in calls)
    state = core.load_job_state(job_id)
    assert state["pairs"][0]["target"] == "甲的人工修改。"
    assert state["pairs"][1]["target"] == "乙的下一段修改。"
    assert workbench._rows_by_index[0].target == "甲的人工修改。"
    assert workbench._rows_by_index[1].target == "乙的下一段修改。"
    assert "正在保存" not in workbench.run_status.line.text()
    assert ("已保存" in workbench.run_status.line.text()
            or "已保存" in workbench.inline_editor.state_label.text())
    assert "✓" in workbench.segment_row_text(0, 0)
    assert "✓" in workbench.segment_row_text(1, 0)


def test_failed_save_is_visible_and_keeps_the_text_as_a_draft(client, monkeypatch):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    window = client["window"]

    def failing(*_args, **_kwargs):
        raise adapter.AdapterError("磁盘已满")

    monkeypatch.setattr(adapter, "submit_edit", failing)
    monkeypatch.setattr(window, "_offer_repetitions", lambda *a, **k: None)
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("不能丢的修改。")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 20, lambda: bool(window.failures)
                 and not window.edits_pending())

    assert any("磁盘已满" in item.get("message", "") for item in window.failures)
    assert workbench.target_edit.toPlainText() == "不能丢的修改。"
    assert "保存失败" in workbench.segment_status.text()
    assert "正在保存" not in workbench.run_status.line.text()
    assert "✓" not in workbench.segment_row_text(0, 0)
    assert not workbench.row_delegate.saved
    # The write really failed (no fake success) and the draft preserves the text.
    assert core.load_job_state(job_id)["pairs"][0]["target"] == "译文0"
    drafts = core.load_translation_drafts(job_id)
    assert any(item.get("text") == "不能丢的修改。" for item in drafts.values())

    # The forced refresh that restores the disk truth must not erase the
    # failed text, the draft, or the visible error.
    deadline = time.monotonic() + 20
    while (window._state_load_in_flight or window._force_full_poll) \
            and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert workbench.target_edit.toPlainText() == "不能丢的修改。"
    assert workbench._rows_by_index[0].has_draft
    assert "保存失败" in workbench.segment_status.text()


def test_save_error_does_not_leak_to_another_task(client, monkeypatch):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_a = _seed_job(client, ["甲。", "乙。"], name="error-a.docx")
    job_b = _seed_job(client, ["丙。", "丁。"], name="error-b.docx")
    window = client["window"]
    _open(client, job_a)

    def failing(*_args, **_kwargs):
        raise adapter.AdapterError("磁盘已满")

    monkeypatch.setattr(adapter, "submit_edit", failing)
    monkeypatch.setattr(window, "_offer_repetitions", lambda *a, **k: None)
    workbench = window.workbench
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("甲失败。")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 20, lambda: bool(window.failures)
                 and not window.edits_pending())
    assert "保存失败" in workbench.segment_status.text()

    window.open_job(job_b)
    open_job_and_wait(window, job_b)
    workbench = window.workbench
    workbench.select_segment(0)
    app.processEvents()
    assert "保存失败" not in workbench.segment_status.text()
    assert "正在保存" not in workbench.run_status.line.text()


def test_same_segment_consecutive_saves_keep_submission_order(client, monkeypatch):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    entered, release = threading.Event(), threading.Event()
    real_submit = adapter.submit_edit
    texts: list[str] = []

    def slow_submit(job, index, text, **kwargs):
        texts.append(text)
        if len(texts) == 1:
            entered.set()
            assert release.wait(15)
        return real_submit(job, index, text, **kwargs)

    monkeypatch.setattr(adapter, "submit_edit", slow_submit)
    monkeypatch.setattr(window, "_offer_repetitions", lambda *a, **k: None)
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("第一次提交")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 20, entered.is_set)
    workbench.set_editor_text_for_test("第二次提交")
    window.submit_edit(0)
    window.flush_edits_now()
    assert texts == ["第一次提交"]
    release.set()
    _settle_save(window, app)

    assert texts == ["第一次提交", "第二次提交"]
    assert core.load_job_state(job_id)["pairs"][0]["target"] == "第二次提交"
    assert workbench._rows_by_index[0].target == "第二次提交"
    assert 0 not in workbench._pending_saved
    assert "✓" in workbench.segment_row_text(0, 0)
