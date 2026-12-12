"""#151 C3 acceptance: the workbench apply entry feeds the adoption transaction.

The engine transaction itself is covered by ``tests/propagation_adopt_test.py``;
these tests cover the workbench wiring: menu/shortcut, preview → confirm →
background apply, fresh-draft re-check, busy refusal with zero side effects,
and the cancel/failure boundary (no text change).
"""
from __future__ import annotations

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from folith.qt import adapter, i18n, platform_ui, views  # noqa: E402


def _pump(app, seconds=0.2):
    deadline = time.time() + seconds
    while time.time() < deadline:
        app.processEvents()


@pytest.fixture()
def bench(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    sources = ["Repeated sentence.", "Repeated sentence.",
               "Repeated sentence.", "Repeated sentence.",
               "Repeated sentence.", "Different sentence."]
    job_id = "propagationapply1"
    state = core.new_job_state("prop.docx")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "source_lang": "English",
        "target_lang": "简体中文",
        "paras": sources,
        "pairs": [
            {"source": sources[0], "target": "旧译0", "segment_uid": "s0"},
            {"source": sources[1], "target": "旧译1", "segment_uid": "s1"},
            {"source": sources[2], "target": "旧译2", "segment_uid": "s2"},
            {"source": sources[3], "target": "导入只读", "segment_uid": "s3",
             "readonly": True},
            {"source": sources[4], "target": "已审校旧译", "segment_uid": "s4",
             "reviewed": True},
            {"source": sources[5], "target": "别的", "segment_uid": "s5"},
        ],
        "findings": [],
        "review_stats": {},
        "use_tm": False,
    })
    core.save_job_state(job_id, state)
    config = adapter.EngineConfig(target_lang="简体中文")
    view = views.WorkbenchView()
    view.resize(1300, 800)
    view.show()
    view.load(job_id, config, adapter.load_state(job_id),
              adapter.segment_rows(job_id), [])
    view._select_only(0)
    app.processEvents()
    yield view, app, job_id
    view.flush_draft()
    view.hide()
    view.deleteLater()
    app.processEvents()


def _snapshot(core, job_id):
    state = core.load_job_state(job_id)
    draft_path = core.translation_drafts_path(job_id)
    drafts = draft_path.read_bytes() if draft_path.exists() else None
    return state, drafts


def _apply_with(view, app, monkeypatch, *, confirm=True):
    from folith.qt import tm_propagation

    monkeypatch.setattr(tm_propagation, "_confirm_apply",
                        lambda _view, _preview: confirm)
    view.propagation_apply_action.trigger()
    assert view.propagation_controller.runner.wait_for_done(5000)
    _pump(app)


def test_apply_entry_is_separate_from_the_readonly_preview(bench):
    from folith.qt import tm_propagation

    view, _app, _job_id = bench
    assert view.propagation_action.text() == i18n.tr("预览相同原文段")
    assert view.propagation_apply_action.text() == i18n.tr("应用到相同原文段")
    assert view.propagation_apply_action is not view.propagation_action
    labels = [item.text() for item in view.segment_more_button.menu().actions()]
    assert i18n.tr("应用到相同原文段") in labels
    assert i18n.tr("预览相同原文段") in labels
    assert not any("撤销" in label for label in labels), (
        "batch undo stays out of scope, matching #784")
    assert view.propagation_apply_action.shortcut() \
        == platform_ui.shortcut("propagation_apply")
    assert platform_ui.shortcut_text("propagation_apply") \
        in view.propagation_apply_action.toolTip()
    assert view.propagation_apply_action in view.target_edit.actions()
    i18n.set_language("zh-CN")
    assert "相同原文" in tm_propagation._apply_preview_text(
        {"rows": [1, 2], "already_correct": [], "protected": [], "excluded": []})
    i18n.set_language("zh-CN")


def test_apply_updates_only_eligible_identical_source_segments(bench, monkeypatch):
    import core

    view, app, job_id = bench
    view.target_edit.setPlainText("统一译文")
    view._dirty = True
    drafts_before = _snapshot(core, job_id)[1]

    _apply_with(view, app, monkeypatch)

    state = core.load_job_state(job_id)
    assert state["pairs"][1]["target"] == "统一译文"
    assert state["pairs"][2]["target"] == "统一译文"
    assert state["pairs"][0]["target"] == "旧译0", "the source segment is not rewritten"
    assert state["pairs"][3]["target"] == "导入只读", "imported readonly is protected"
    assert state["pairs"][4]["target"] == "已审校旧译", "reviewed is protected"
    assert state["pairs"][5]["target"] == "别的", "different source is untouched"
    assert view.target_edit.toPlainText() == "统一译文", (
        "the editor keeps the user's text; apply never flushes it")
    assert _snapshot(core, job_id)[1] == drafts_before, (
        "applying must not write the current draft as a side effect")


def test_shortcut_triggers_the_apply_entry_on_the_visible_editor(bench, monkeypatch):
    from folith.qt import tm_propagation

    view, app, _job_id = bench
    calls = []
    monkeypatch.setattr(tm_propagation, "_confirm_apply",
                        lambda _view, preview: calls.append(preview) or False)
    view.target_edit.setFocus()
    _pump(app, 0.05)
    QTest.keySequence(view.target_edit,
                      platform_ui.shortcut("propagation_apply"))
    _pump(app, 0.05)
    assert calls, "the platform shortcut must reach the apply confirmation"


def test_manual_edit_after_preview_is_rechecked_and_skipped(bench, monkeypatch):
    import core
    from folith import propagation_adopt
    from folith.qt import tm_propagation

    view, app, job_id = bench

    def confirm_with_manual_edit(_view, _preview):
        adapter.save_draft(job_id, "s1", "人工改译", baseline="旧译1")
        return True

    monkeypatch.setattr(tm_propagation, "_confirm_apply", confirm_with_manual_edit)
    real_adopt = propagation_adopt.adopt_identical_source_exclusive
    seen = {}

    def capture_adopt(*args, **kwargs):
        result = real_adopt(*args, **kwargs)
        seen.update(result)
        return result

    monkeypatch.setattr(propagation_adopt,
                        "adopt_identical_source_exclusive", capture_adopt)
    view.target_edit.setPlainText("统一译文")
    view.propagation_apply_action.trigger()
    assert view.propagation_controller.runner.wait_for_done(5000)
    _pump(app)

    state = core.load_job_state(job_id)
    assert state["pairs"][1]["target"] == "旧译1", "a fresh draft wins over the preview"
    assert state["pairs"][2]["target"] == "统一译文"
    assert core.load_translation_drafts(job_id)["s1"]["text"] == "人工改译"
    assert any(item.get("segment_uid") == "s1"
               and item.get("reason") == "draft_added"
               for item in seen.get("skipped") or [])


def test_user_cancel_leaves_text_and_candidates_untouched(bench, monkeypatch):
    import core

    view, app, job_id = bench
    before_state, before_drafts = _snapshot(core, job_id)
    view.target_edit.setPlainText("统一译文")
    _apply_with(view, app, monkeypatch, confirm=False)
    assert _snapshot(core, job_id) == (before_state, before_drafts)
    assert not (before_state.get("candidates") or [])


def test_failed_transaction_leaves_state_and_drafts_untouched(bench, monkeypatch):
    import core
    from folith import propagation_adopt

    view, app, job_id = bench
    seen = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda _p, title, body: seen.append(body)))
    view.target_edit.setPlainText("统一译文")
    before_state, before_drafts = _snapshot(core, job_id)

    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(propagation_adopt,
                        "adopt_identical_source_exclusive", fail)
    _apply_with(view, app, monkeypatch)

    assert _snapshot(core, job_id) == (before_state, before_drafts)
    assert seen and "未修改任何段落" in seen[0]


def test_busy_execution_lock_refuses_with_zero_side_effects(bench, monkeypatch):
    import core
    from folith import job_lock

    view, _app, job_id = bench
    seen = []
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda _p, _title, body: seen.append(body)))
    lock = job_lock.acquire(core.job_dir(job_id) / ".worker.lock", blocking=False)
    assert lock is not None
    try:
        before = _snapshot(core, job_id)
        view.propagation_apply_action.trigger()
        assert _snapshot(core, job_id) == before
        assert seen and "后台处理" in seen[-1]
        assert not view.propagation_controller.runner.busy
    finally:
        lock.close()


def test_second_apply_while_one_is_running_is_refused(bench, monkeypatch):
    import core
    from folith import propagation_adopt
    from folith.qt import tm_propagation

    view, app, job_id = bench
    seen = []
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda _p, _title, body: seen.append(body)))
    monkeypatch.setattr(tm_propagation, "_confirm_apply",
                        lambda _view, _preview: True)
    started = threading.Event()
    release = threading.Event()
    real_adopt = propagation_adopt.adopt_identical_source_exclusive

    def blocked_adopt(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return real_adopt(*args, **kwargs)

    monkeypatch.setattr(propagation_adopt,
                        "adopt_identical_source_exclusive", blocked_adopt)
    view.target_edit.setPlainText("统一译文")
    view.propagation_apply_action.trigger()
    assert started.wait(5)
    assert view.propagation_controller.runner.busy
    before = _snapshot(core, job_id)

    view.propagation_apply_action.trigger()
    assert "正在应用" in seen[-1]
    assert _snapshot(core, job_id) == before, (
        "a refused concurrent apply must not touch state, drafts or candidates")

    release.set()
    assert view.propagation_controller.runner.wait_for_done(5000)
    _pump(app)
    assert core.load_job_state(job_id)["pairs"][2]["target"] == "统一译文"


def _second_job(core, job_id="propagationapply2"):
    state = core.new_job_state("b.docx")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "source_lang": "English",
        "target_lang": "简体中文",
        "paras": ["B repeated.", "B repeated.", "B other."],
        "pairs": [
            {"source": "B repeated.", "target": "B旧译0", "segment_uid": "b0"},
            {"source": "B repeated.", "target": "B旧译1", "segment_uid": "b1"},
            {"source": "B other.", "target": "B别的", "segment_uid": "b2"},
        ],
        "findings": [],
        "review_stats": {},
        "use_tm": False,
    })
    core.save_job_state(job_id, state)
    return job_id


def test_confirm_dialog_defaults_to_cancel_not_apply(bench):
    """B1: Enter/Escape on the confirmation must not rewrite a batch."""
    from folith.qt import tm_propagation

    view, _app, _job_id = bench
    seen = {}

    def inspect_and_cancel():
        box = QApplication.activeModalWidget()
        assert isinstance(box, QMessageBox)
        seen["default"] = box.defaultButton().text()
        seen["escape"] = box.escapeButton().text()
        seen["buttons"] = sorted(button.text() for button in box.buttons())
        box.reject()

    QTimer.singleShot(0, inspect_and_cancel)
    preview = {"rows": [1], "already_correct": [], "protected": [], "excluded": []}
    assert tm_propagation._confirm_apply(view, preview) is False
    assert seen["default"] == i18n.tr("取消")
    assert seen["escape"] == i18n.tr("取消")
    assert seen["buttons"] == sorted([i18n.tr("应用"), i18n.tr("取消")])


def test_background_result_is_not_applied_after_a_task_switch(bench, monkeypatch):
    """B2: a finished job must never refresh another task's workbench."""
    import core
    from folith import propagation_adopt
    from folith.qt import tm_propagation

    view, app, job_a = bench
    job_b = _second_job(core)
    notices, infos, warnings = [], [], []
    monkeypatch.setattr(view, "set_task_notice",
                        lambda *args, **_kwargs: notices.append(args))
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda _p, _t, body: infos.append(body)))
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda _p, _t, body: warnings.append(body)))
    monkeypatch.setattr(tm_propagation, "_confirm_apply",
                        lambda _view, _preview: True)
    started = threading.Event()
    release = threading.Event()
    real_adopt = propagation_adopt.adopt_identical_source_exclusive

    def blocked_adopt(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return real_adopt(*args, **kwargs)

    monkeypatch.setattr(propagation_adopt,
                        "adopt_identical_source_exclusive", blocked_adopt)
    view.target_edit.setPlainText("A统一译文")
    view.propagation_apply_action.trigger()
    assert started.wait(5)

    config = adapter.EngineConfig(target_lang="简体中文")
    view.load(job_b, config, adapter.load_state(job_b),
              adapter.segment_rows(job_b), [])
    _pump(app)
    before_b = core.load_job_state(job_b)

    release.set()
    assert view.propagation_controller.runner.wait_for_done(5000)
    _pump(app)

    assert view.job_id == job_b
    assert view._state["filename"] == "b.docx"
    assert [pair["target"] for pair in view._state["pairs"]] == [
        "B旧译0", "B旧译1", "B别的"]
    assert core.load_job_state(job_b) == before_b
    assert core.load_job_state(job_a)["pairs"][2]["target"] == "A统一译文"
    assert not notices and not infos and not warnings, (
        "an old task's completion must not notify the newly selected task")


def test_busy_title_is_translated_in_every_catalog():
    """B3: the busy title is a dynamic i18n argument; static checks miss it."""
    from folith.qt import tm_propagation

    try:
        for code, _label in i18n.available_languages():
            assert i18n.has_entry(code, tm_propagation._BUSY_TITLE), (
                f"{code} is missing the busy title")
            i18n.set_language(code)
            assert i18n.tr(tm_propagation._BUSY_TITLE).strip()
    finally:
        i18n.set_language("zh-CN")


def test_idle_busy_probe_does_not_create_the_worker_lock(bench, monkeypatch):
    """B4: probing an idle task must leave its directory exactly as it was."""
    import core
    from folith.qt import tm_propagation

    view, _app, job_id = bench
    lock_path = core.job_dir(job_id) / ".worker.lock"
    # ``view.load`` may have inherited a lock file from the fixture's import;
    # this test is about the probe itself, so start from a clean idle task.
    lock_path.unlink(missing_ok=True)
    assert not lock_path.exists()
    confirmations = []
    monkeypatch.setattr(tm_propagation, "_confirm_apply",
                        lambda _view, preview: confirmations.append(preview) or False)

    view.propagation_apply_action.trigger()

    assert confirmations, "an idle task should reach the confirmation"
    assert not lock_path.exists(), (
        "the busy probe must not create .worker.lock on an idle task")


def test_closing_progress_ignores_the_result_but_keeps_the_saved_text(
        bench, monkeypatch):
    """N2: closing the progress window detaches the UI, not the transaction."""
    import core
    from folith import propagation_adopt
    from folith.qt import tm_propagation

    view, app, job_id = bench
    monkeypatch.setattr(tm_propagation, "_confirm_apply",
                        lambda _view, _preview: True)
    started = threading.Event()
    release = threading.Event()
    real_adopt = propagation_adopt.adopt_identical_source_exclusive

    def blocked_adopt(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return real_adopt(*args, **kwargs)

    monkeypatch.setattr(propagation_adopt,
                        "adopt_identical_source_exclusive", blocked_adopt)
    view.target_edit.setPlainText("统一译文")
    view.propagation_apply_action.trigger()
    assert started.wait(5)
    controller = view.propagation_controller
    assert controller._progress is not None
    controller._progress.close()
    _pump(app)
    assert controller._progress_dismissed is True

    release.set()
    assert controller.runner.wait_for_done(5000)
    _pump(app)

    assert core.load_job_state(job_id)["pairs"][2]["target"] == "统一译文"
    assert view._state["pairs"][2]["target"] == "旧译2", (
        "a dismissed progress window leaves the view for the user to reopen")
