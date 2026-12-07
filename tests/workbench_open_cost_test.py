"""#454: the three hotspots must stay off the GUI-thread open path.

Each test fails if the fix is reverted:

* the whole-document word count runs *inside* ``WorkbenchView.load`` again;
* the delivery preview (which fingerprints every finding) runs inside ``load``;
* hiding the floating editor is allowed to re-enter the row pipeline through the
  focus change.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

pytest.importorskip("PySide6")

import core  # noqa: E402
from folith import word_count as word_count_module  # noqa: E402
from folith.qt import adapter, open_deferral, style, views  # noqa: E402


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    from PySide6.QtWidgets import QApplication

    output = tmp_path_factory.mktemp("open-cost")
    core.OUTPUT_DIR = output
    application = QApplication.instance() or QApplication([])
    style.apply_theme(application, "light")
    return application


def _state(segments: int = 400) -> dict:
    state = core.new_job_state("archive.txt")
    state.update(p1_done=True, p2_done=True)
    state["paras"] = [f"The illustrated archive contains page {index}."
                      for index in range(segments)]
    state["pairs"] = [{"source": source, "target": f"档案第 {index} 页",
                       "segment_uid": f"s{index}"}
                      for index, source in enumerate(state["paras"])]
    return state


def _open(app, state: dict, job_id: str = "open-cost"):
    """Persist once and hand back the *persisted* state (the revision moves)."""
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    view = views.WorkbenchView()
    view.resize(1200, 800)
    view.show()
    app.processEvents()
    rows = adapter.segment_rows(job_id, state)
    return view, rows, state, job_id


def test_the_word_count_is_not_built_inside_open(app, monkeypatch):
    JOB = "open-cost-word"
    state = _state()
    view, rows, state, job_id = _open(app, state, JOB)
    calls = []
    original = word_count_module.document_count
    monkeypatch.setattr(word_count_module, "document_count",
                        lambda all_rows: calls.append(len(all_rows)) or original(all_rows))
    try:
        view.load(job_id, adapter.EngineConfig(target_lang="简体中文"),
                  state, rows, [])
        assert calls == [], "整份字数统计又回到打开路径里了"
        app.processEvents()
        assert calls, "延迟统计没有跑，底栏字数永远不更新"
        assert view._word_count is not None
    finally:
        view.close()


def test_the_delivery_preview_is_not_built_inside_open(app, monkeypatch):
    JOB = "open-cost-delivery"
    state = _state()
    view, rows, state, job_id = _open(app, state, JOB)
    calls = []
    original = adapter.delivery_preview
    monkeypatch.setattr(adapter, "delivery_preview",
                        lambda job_id, config=None, **kwargs:
                        calls.append(job_id) or original(job_id, config, **kwargs))
    try:
        view.load(job_id, adapter.EngineConfig(target_lang="简体中文"),
                  state, rows, [])
        assert calls == [], "交付预检（含逐条指纹）又同步跑在打开路径里了"
        app.processEvents()
        assert calls, "延迟的交付预检没有跑，交付页会是空的"
    finally:
        view.close()


def test_the_placement_code_hides_through_the_guard(app, monkeypatch):
    """#454 item 3: every hide in the placement path goes through the guard.

    Offscreen Qt cannot reproduce the real-window focus chain that re-entered the
    row pipeline (P2-0r2 measured it on a real window), so the regression test
    pins what can be pinned: the placement code must call the guarded helper, and
    that helper must hold the selection guard while ``hide_all`` runs.  Reverting
    to a bare ``editor.hide_all()`` turns this red.
    """
    JOB = "open-cost-hide"
    state = _state()
    view, rows, state, job_id = _open(app, state, JOB)
    calls = []
    real = open_deferral.hide_inline_editor

    def spy(target):
        calls.append(target)
        real(target)

    monkeypatch.setattr(open_deferral, "hide_inline_editor", spy)
    try:
        view.load(job_id, adapter.EngineConfig(target_lang="简体中文"),
                  state, rows, [])
        app.processEvents()
        view._active_position = -1          # nothing to place: the code must hide
        view._place_inline_editor()
        assert calls == [view], "隐藏没有走守卫（直接调了 editor.hide_all）"
        assert view._syncing_segment_selection is False, "守卫必须复位"
    finally:
        view.close()


def test_the_guard_is_up_while_hiding(app):
    """The guarded helper holds the selection guard for the whole ``hide_all``."""
    JOB = "open-cost-guard"
    state = _state()
    view, rows, state, job_id = _open(app, state, JOB)
    seen = []
    original = view.inline_editor.hide_all

    def spy():
        seen.append(view._syncing_segment_selection)
        original()

    view.inline_editor.hide_all = spy
    try:
        view.load(job_id, adapter.EngineConfig(target_lang="简体中文"),
                  state, rows, [])
        app.processEvents()
        seen.clear()
        open_deferral.hide_inline_editor(view)
        assert seen == [True], f"隐藏时没有抬起选区守卫：{seen}"
    finally:
        view.close()


def test_deferred_delivery_resyncs_header_stage_action_without_poll(app):
    """#454 (CX-133): once deferred delivery lands, the header action updates too."""
    JOB = "open-cost-deferred-stage"
    state = _state(400)
    view, rows, state, job_id = _open(app, state, JOB)
    try:
        view.load(job_id, adapter.EngineConfig(target_lang="简体中文",
                                               enable_review=False,
                                               enable_report=False),
                  state, rows, [])
        app.processEvents()
        assert view._delivery_preview.get("can_deliver") is True
        assert view.deliver_button.isEnabled() is True
        assert (view._stage_action or {}).get("kind") == "deliver", (
            f"延后交付预检落地后头部动作未同步：{view._stage_action!r}"
        )
    finally:
        view.close()


def test_main_window_open_deliverable_job_has_freeze_action_without_poll(app, tmp_path):
    """#454 (CX-133): opening a 400-segment deliverable job via MainWindow exposes
    the header freeze action immediately without waiting for periodic polling."""
    import time
    from folith.desktop import paths
    from folith.qt import window

    config = adapter.EngineConfig(target_lang="简体中文", enable_review=False, enable_report=False)
    main = window.MainWindow(config, paths.resolve_paths(), None)
    main.timer.stop()
    main.show()
    app.processEvents()
    try:
        job = "open-cost-mw-deliverable"
        state = _state(400)
        state.update(source_lang="English", target_lang="简体中文")
        core.save_job_state(job, state)
        wb = main.workbench
        snapshots = []
        main.open_job(job, after_open=lambda: snapshots.append({
            "can_deliver": wb._delivery_preview.get("can_deliver"),
            "button_enabled": wb.deliver_button.isEnabled(),
            "action": wb._stage_action,
        }))
        deadline = time.monotonic() + 10.0
        while not snapshots and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert snapshots, "MainWindow.open_job did not finish"
        after_open = snapshots[0]
        assert after_open["can_deliver"] is True, after_open
        assert after_open["button_enabled"] is True, after_open
        assert (after_open["action"] or {}).get("kind") == "deliver", after_open
        # Let any queued singleShot callbacks drain with periodic polling still stopped.
        drain_until = time.monotonic() + 0.3
        while time.monotonic() < drain_until:
            app.processEvents()
            time.sleep(0.01)
        assert wb._delivery_preview.get("can_deliver") is True
        assert wb.deliver_button.isEnabled() is True
        assert (wb._stage_action or {}).get("kind") == "deliver"
    finally:
        main.close()
