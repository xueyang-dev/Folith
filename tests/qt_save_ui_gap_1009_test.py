"""OC-276 / #1009: saved-edit GUI work stays small and off the hot path."""
from __future__ import annotations

import sys
import threading
import time

from qt_client_window_test import client, qt_app  # noqa: F401
from qt_save_edit_background_1009_test import _seed_job
from folith.qt.selftest import open_job_and_wait


def _open_settled(env, job_id: str):
    window, app = env["window"], env["app"]
    open_job_and_wait(window, job_id)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        app.processEvents()
        if (not window._state_load_in_flight
                and window._cached_models is not None
                and not getattr(window, "_save_projection_in_flight", False)
                and not getattr(window, "_warmup_in_flight", False)):
            break
        time.sleep(0.005)
    window.timer.stop()
    return window.workbench


def _settle_save(window, app, timeout: float = 20.0) -> None:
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


def test_review_view_digest_is_computed_on_the_worker_not_the_gui_thread(
        client, monkeypatch):  # noqa: F811
    app = client["app"]
    job_id = _seed_job(
        client, ["甲。", "乙。", "丙。"],
        findings=[{
            "finding_id": "f-1", "type": "check", "severity": "actionable",
            "segment_index": 1, "summary": "需要确认", "reason": "需要确认",
            "resolved": False, "status": "open",
        }])
    workbench = _open_settled(client, job_id)
    window = client["window"]
    workbench.show_page("review")
    app.processEvents()
    # The first switch to the review page may build the legacy signature once
    # from the open-time model; from now on worker projections carry it.
    gui = threading.get_ident()
    calls: list[int] = []
    from folith.qt import review_panel

    real_digest = review_panel.view_content_digest

    def spy(view):
        calls.append(threading.get_ident())
        return real_digest(view)

    monkeypatch.setattr(review_panel, "view_content_digest", spy)
    workbench.select_segment(1)
    app.processEvents()
    workbench.set_editor_text_for_test("乙的人工修改。")
    window.submit_edit(1)
    window.flush_edits_now()
    _settle_save(window, app)

    assert calls, "the worker projection should compute the review digest"
    assert all(tid != gui for tid in calls), (
        "hashing the review view on the GUI thread was the >1 s save gap")
    assert isinstance(workbench.review_panel.view().get("_view_digest"), str)


def test_save_runtime_and_stage_reuse_blocking_items_without_rescanning(
        client, monkeypatch):  # noqa: F811
    from folith import delivery

    adapter, app = client["adapter"], client["app"]
    job_id = _seed_job(
        client, ["甲。", "乙。"],
        findings=[{
            "finding_id": "f-block", "type": "check", "severity": "blocking",
            "segment_index": 1, "summary": "阻断", "reason": "阻断",
            "resolved": False, "status": "open",
        }])
    workbench = _open_settled(client, job_id)
    app.processEvents()
    workbench.select_segment(1)
    workbench.set_editor_text_for_test("乙的修改。")
    client["window"].submit_edit(1)
    client["window"].flush_edits_now()
    _settle_save(client["window"], app)

    delivery_calls: list[int] = []
    adapter_calls: list[int] = []
    real_delivery = delivery.unresolved_blocking
    real_adapter = adapter.unresolved_blocking

    def spy_delivery(state):
        delivery_calls.append(1)
        return real_delivery(state)

    def spy_adapter(job, state=None):
        adapter_calls.append(1)
        return real_adapter(job, state)

    monkeypatch.setattr(delivery, "unresolved_blocking", spy_delivery)
    monkeypatch.setattr(adapter, "unresolved_blocking", spy_adapter)
    workbench._last_runtime = {"status": "completed"}
    workbench._blocking_items_cached = [{"id": "cached-blocker"}]
    workbench._blocking_cached = 1
    from folith.application.next_step import blocking_state_version
    workbench._blocking_state_version = blocking_state_version(workbench._state)
    workbench._render_runtime()
    workbench._render_stage()
    assert delivery_calls == [], "finished-run label and stage must reuse the cached blockers"
    assert adapter_calls == [], "the cached blocking list must not be rescanned"

    # Without a cached list the scan runs exactly once, not once per label.
    workbench._blocking_items_cached = None
    workbench._blocking_cached = None
    workbench._blocking_state_version = None
    delivery_calls.clear()
    adapter_calls.clear()
    workbench._render_runtime()
    workbench._render_stage()
    assert len(adapter_calls) == 1
    assert len(delivery_calls) == 1


def test_next_step_does_not_trust_stale_blocking_facts():
    from folith.application.next_step import blocking_state_version, next_step

    state = {
        "p1_done": True, "p2_done": True,
        "paras": ["原文一。"],
        "pairs": [{"segment_uid": "s0", "source": "原文一。", "target": "译文一。"}],
        "findings": [],
    }
    review = {"readiness": {"required": False, "ready": True},
              "queue_counts": {"blocking": 0}}
    delivery = {"blocking_count": 0, "review_gate_required": False,
                "review_gate_ready": True}
    facts = {"blocking_count": 0,
             "blocking_state_version": blocking_state_version(state)}
    state["findings"].append({
        "type": "check", "severity": "blocking", "segment_index": 0,
        "summary": "新增阻断", "reason": "新增阻断",
        "resolved": False, "status": "open",
    })
    assert next_step(state, review=review, delivery=delivery, facts=facts) == {
        "kind": "review", "target": "review", "reason": "blocking"}
    # No version marker at all also takes the scan fallback.
    assert next_step(state, review=review, delivery=delivery,
                     facts={"blocking_count": 0}) == {
        "kind": "review", "target": "review", "reason": "blocking"}


def test_next_step_skips_scan_only_when_blocking_version_matches(monkeypatch):
    from folith import delivery as delivery_module
    from folith.application.next_step import blocking_state_version, next_step

    state = {
        "p1_done": True, "p2_done": True,
        "paras": ["原文一。"],
        "pairs": [{"segment_uid": "s0", "source": "原文一。", "target": "译文一。"}],
        "findings": [],
    }
    review = {"readiness": {"required": False, "ready": True},
              "queue_counts": {"blocking": 0}}
    delivery = {"blocking_count": 0, "review_gate_required": False,
                "review_gate_ready": True}
    current = blocking_state_version(state)
    calls: list[int] = []
    real = delivery_module.unresolved_blocking

    def spy(value):
        calls.append(1)
        return real(value)

    monkeypatch.setattr(delivery_module, "unresolved_blocking", spy)
    step = next_step(state, review=review, delivery=delivery,
                     facts={"blocking_count": 0,
                            "blocking_state_version": current})
    assert step == {"kind": "deliver", "target": "delivery",
                    "reason": "delivery"}
    assert calls == []

    stale = blocking_state_version(state)
    state["findings"].append({
        "type": "check", "severity": "blocking", "segment_index": 0,
        "summary": "新增阻断", "reason": "新增阻断",
        "resolved": False, "status": "open",
    })
    assert stale != blocking_state_version(state)
    step = next_step(state, review=review, delivery=delivery,
                     facts={"blocking_count": 0,
                            "blocking_state_version": stale})
    assert step == {"kind": "review", "target": "review", "reason": "blocking"}
    assert len(calls) == 1


def test_event_loop_gaps_during_save_stay_under_one_second(client):  # noqa: F811
    """The save path must not block the event loop for a second on a long task."""
    core, app = client["core"], client["app"]
    paragraphs = [f"第 {index} 段原文。" * 4 for index in range(1200)]
    findings = [{
        "finding_id": f"gap-{index}", "type": "check", "severity": "actionable",
        "segment_index": index % 1200, "summary": "合成检查", "reason": "合成检查",
        "resolved": False, "status": "open",
    } for index in range(800)]
    job_id = _seed_job(
        client, paragraphs, findings=findings, name="save-gap.docx")
    workbench = _open_settled(client, job_id)
    window = client["window"]
    workbench.show_page("review")
    app.processEvents()

    workbench.select_segment(7)
    app.processEvents()
    workbench.set_editor_text_for_test("人工修改第 7 段。")
    app.processEvents()
    window.submit_edit(7)
    window.flush_edits_now()
    gaps: list[float] = []
    started = time.perf_counter()
    last = started
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        app.processEvents()
        now = time.perf_counter()
        gaps.append((now - last) * 1000.0)
        last = now
        if (not window.edits_pending()
                and not window._state_load_in_flight
                and not getattr(window, "_save_projection_in_flight", False)
                and getattr(window, "_save_projection_pending", None) is None):
            break
        time.sleep(0.002)
    else:
        raise AssertionError("save did not settle")
    assert core.load_job_state(job_id)["pairs"][7]["target"] == "人工修改第 7 段。"
    assert max(gaps) < 1000.0, f"save blocked the GUI event loop: {max(gaps):.0f} ms"


def test_save_notice_activity_read_runs_off_the_gui_thread(client, monkeypatch):  # noqa: F811
    adapter, app = client["adapter"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。", "丙。"])
    workbench = _open_settled(client, job_id)
    window = client["window"]
    gui = threading.get_ident()
    calls = []
    real = adapter.activity_events

    def spy(*args, **kwargs):
        calls.append(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(adapter, "activity_events", spy)
    workbench.select_segment(1)
    workbench.set_editor_text_for_test("乙的人工修改。")
    window.submit_edit(1)
    window.flush_edits_now()
    _settle_save(window, app)
    loader = getattr(workbench, "_activity_loader", None)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (loader is None or loader.busy):
        app.processEvents()
        time.sleep(0.005)
    assert loader is not None and not loader.busy
    assert calls and all(tid != gui for tid in calls), (
        "the save notice must not read the activity log on the GUI thread")


def test_qt_window_lowers_the_gil_switch_interval():
    from folith.qt import bootstrap

    original = sys.getswitchinterval()
    try:
        sys.setswitchinterval(0.05)
        bootstrap.tune_gil_scheduling()
        assert bootstrap.GIL_SWITCH_SECONDS == 0.001
        assert sys.getswitchinterval() == 0.001
    finally:
        sys.setswitchinterval(original)
