"""#1009: saving one edit touches only its row; review/delivery rebuild off-thread."""
from __future__ import annotations

import threading
import time

from qt_client_window_test import _make_docx, _pump, client, qt_app  # noqa: F401
from folith.qt.selftest import open_job_and_wait


def _seed_job(env, paragraphs, *, findings=None, name="save-bg.docx"):
    adapter, core, tmp = env["adapter"], env["core"], env["tmp"]
    source = tmp / name
    source.write_bytes(_make_docx([name]))
    job_id = adapter.import_documents(
        [source], adapter.EngineConfig(target_lang="简体中文", enable_report=False))[0].job_id
    state = core.load_job_state(job_id) or {}
    state["paras"] = list(paragraphs)
    state["pairs"] = [
        {"segment_uid": f"s{i}", "source": text, "target": f"译文{i}",
         "reviewed": False}
        for i, text in enumerate(paragraphs)
    ]
    state["p1_done"] = True
    state["p2_done"] = True
    state["findings"] = list(findings or [])
    state["delivery_status"] = "draft"
    core.save_job_state(job_id, state)
    return job_id


def _open(env, job_id):
    window, app = env["window"], env["app"]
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
    assert not window._state_load_in_flight
    return window.workbench


def _settle_save(window, app, timeout=30.0):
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
    raise AssertionError("saved-edit projection did not settle")


def test_saved_edit_updates_only_its_row_and_rebuilds_projection_off_thread(
        client, monkeypatch):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。", "丙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    assert workbench.deliver_button.isEnabled() is True

    gui = threading.get_ident()
    review_calls: list[int] = []
    delivery_calls: list[int] = []
    segments_rendered: list[bool] = []
    real_review, real_delivery = adapter.review_queue, adapter.delivery_preview

    def spy_review(*args, **kwargs):
        review_calls.append(threading.get_ident())
        return real_review(*args, **kwargs)

    def spy_delivery(*args, **kwargs):
        delivery_calls.append(threading.get_ident())
        return real_delivery(*args, **kwargs)

    original_render_segments = workbench._render_segments
    monkeypatch.setattr(adapter, "review_queue", spy_review)
    monkeypatch.setattr(adapter, "delivery_preview", spy_delivery)
    monkeypatch.setattr(workbench, "_render_segments",
                        lambda: segments_rendered.append(True) or original_render_segments())

    workbench.select_segment(1)
    app.processEvents()
    workbench.set_editor_text_for_test("乙的人工修改。")
    app.processEvents()
    window.submit_edit(1)
    window.flush_edits_now()

    # Immediate feedback: row shows the new text, the delivery gate is closed.
    assert workbench._rows_by_index[1].target == "乙的人工修改。"
    assert workbench.deliver_button.isEnabled() is False
    assert workbench._delivery_preview.get("can_deliver") is not True
    assert workbench._stage_action is None

    _settle_save(window, app)
    assert not segments_rendered, "saving one segment must not rebuild the whole grid"
    assert review_calls and all(tid != gui for tid in review_calls)
    assert delivery_calls and all(tid != gui for tid in delivery_calls)

    state = core.load_job_state(job_id)
    assert state["pairs"][1]["target"] == "乙的人工修改。"
    assert state["pairs"][1]["human_edited"] is True
    assert workbench._rows_by_index[1].target == "乙的人工修改。"
    assert workbench._rows_by_index[1].human_edited is True

    full_delivery = real_delivery(job_id, window.config, state=state)
    assert workbench._delivery_preview == full_delivery
    full_review = real_review(job_id, state)
    workbench.show_page("review")
    app.processEvents()
    panel_view = workbench.review_panel.view()
    assert panel_view["queue_counts"] == full_review["queue_counts"]
    assert panel_view["readiness"]["status"] == full_review["readiness"]["status"]
    assert panel_view["filter_counts"] == full_review["filter_counts"]
    assert len(panel_view.get("queue_items") or []) == len(full_review["queue_items"])


def test_stale_saved_projection_cannot_overwrite_a_newer_save(client, monkeypatch):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。", "丙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    gui = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    real_models = adapter.workbench_models
    calls = []

    def blocking_models(job, state, **kwargs):
        if threading.get_ident() != gui and job == job_id and not calls:
            calls.append(job)
            entered.set()
            assert release.wait(15)
        return real_models(job, state, **kwargs)

    monkeypatch.setattr(adapter, "workbench_models", blocking_models)
    workbench.select_segment(1)
    workbench.set_editor_text_for_test("乙的第一次修改。")
    window.submit_edit(1)
    window.flush_edits_now()
    assert _pump(app, 20, entered.is_set)

    # Save a newer edit while the first projection is still held in flight.
    workbench.select_segment(2)
    workbench.set_editor_text_for_test("丙的第二次修改。")
    window.submit_edit(2)
    window.flush_edits_now()
    assert _pump(app, 20, lambda: not window.edits_pending())
    release.set()
    _settle_save(window, app)

    state = core.load_job_state(job_id)
    assert state["pairs"][1]["target"] == "乙的第一次修改。"
    assert state["pairs"][2]["target"] == "丙的第二次修改。"
    assert window._cached_state["pairs"][1]["target"] == "乙的第一次修改。"
    assert window._cached_state["pairs"][2]["target"] == "丙的第二次修改。"
    assert workbench._rows_by_index[1].target == "乙的第一次修改。"
    assert workbench._rows_by_index[2].target == "丙的第二次修改。"
    assert workbench._delivery_preview == client["adapter"].delivery_preview(
        job_id, window.config, state=state)


def test_delivery_cannot_start_while_save_is_pending(client, monkeypatch):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    assert workbench.deliver_button.isEnabled() is True
    delivered = []
    monkeypatch.setattr(adapter, "deliver",
                        lambda *args, **kwargs: delivered.append((args, kwargs)))
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("甲的待保存修改。")
    window.submit_edit(0)
    assert window.edits_pending()
    assert workbench.deliver_button.isEnabled() is False
    assert workbench._delivery_preview["can_deliver"] is False
    window.deliver()
    assert delivered == [], "pending save must not be bypassed by the old preview"
    window.flush_edits_now()
    _settle_save(window, app)
    state = core.load_job_state(job_id)
    assert state["pairs"][0]["target"] == "甲的待保存修改。"
    assert workbench._delivery_preview["can_deliver"] is (
        adapter.delivery_preview(job_id, window.config, state=state)["can_deliver"])


def test_background_review_and_delivery_match_full_recompute_with_findings(client):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_id = _seed_job(
        client, ["甲。", "乙。", "丙。"],
        findings=[{
            "finding_id": "f-1", "type": "check", "severity": "actionable",
            "segment_index": 1, "summary": "需要确认", "reason": "需要确认",
            "resolved": False, "status": "open",
        }])
    workbench = _open(client, job_id)
    window = client["window"]
    workbench.select_segment(1)
    workbench.set_editor_text_for_test("乙的人工修改。")
    window.submit_edit(1)
    window.flush_edits_now()
    _settle_save(window, app)

    state = core.load_job_state(job_id)
    full_review = adapter.review_queue(job_id, state)
    workbench.show_page("review")
    app.processEvents()
    view = workbench.review_panel.view()
    assert view["queue_counts"] == full_review["queue_counts"]
    assert view["filter_counts"] == full_review["filter_counts"]
    assert len(view["queue_items"]) == len(full_review["queue_items"])
    full_delivery = adapter.delivery_preview(job_id, window.config, state=state)
    assert workbench._delivery_preview == full_delivery
    assert workbench.deliver_button.isEnabled() is bool(full_delivery["can_deliver"])


def test_background_projection_reads_a_shallow_state_copy(client, monkeypatch):  # noqa: F811
    adapter, app = client["adapter"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    gui = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    real_models = adapter.workbench_models
    captured = {}

    def spy_models(job, state, **kwargs):
        if threading.get_ident() != gui and job == job_id and not captured:
            captured["state"] = state
            captured["cached"] = window._cached_state
            entered.set()
            assert release.wait(15)
        return real_models(job, state, **kwargs)

    monkeypatch.setattr(adapter, "workbench_models", spy_models)
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("甲的新译文。")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 20, entered.is_set)
    assert captured["state"] is not captured["cached"]
    assert captured["state"] is not window._cached_state
    release.set()
    _settle_save(window, app)


def test_switching_job_drops_an_old_saved_projection(client, monkeypatch):  # noqa: F811
    adapter, app = client["adapter"], client["app"]
    job_a = _seed_job(client, ["A 一。", "A 二。"])
    workbench = _open(client, job_a)
    window = client["window"]
    window.timer.stop()
    job_b = _seed_job(client, ["B 一。", "B 二。"], name="save-bg-b.docx")
    assert job_b != job_a
    gui = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    real_models = adapter.workbench_models
    blocked = []

    def blocking_models(job, state, **kwargs):
        if threading.get_ident() != gui and job == job_a and not blocked:
            blocked.append(job)
            entered.set()
            assert release.wait(15)
        return real_models(job, state, **kwargs)

    monkeypatch.setattr(adapter, "workbench_models", blocking_models)
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("A 一改。")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 20, entered.is_set)

    window.open_job(job_b)
    assert _pump(app, 60, lambda: window._current_job_id == job_b
                 and not window._state_load_in_flight
                 and window.workbench.job_id == job_b)
    release.set()
    _settle_save(window, app, timeout=15)
    assert window._current_job_id == job_b
    assert window.workbench.job_id == job_b
    assert window._cached_state["filename"] == "save-bg-b.docx"
    assert window._cached_state["pairs"][0]["target"] == "译文0"
    assert window._cached_state["pairs"][1]["target"] == "译文1"
    assert window.workbench._rows_by_index[0].target == "译文0"


def test_saved_edit_rebaselines_the_delta_model_without_a_full_rebuild(
        client, monkeypatch):  # noqa: F811
    core, app = client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。", "丙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    assert window._delta_model is not None and window._delta_feed is not None
    rebuilds = []
    real_prepare = window._prepare_delta_open

    def counting(job, state):
        rebuilds.append(job)
        return real_prepare(job, state)

    monkeypatch.setattr(window, "_prepare_delta_open", counting)

    workbench.select_segment(0)
    app.processEvents()
    workbench.set_editor_text_for_test("甲的人工修改。")
    app.processEvents()
    window.submit_edit(0)
    window.flush_edits_now()
    workbench.select_segment(2)
    app.processEvents()
    workbench.set_editor_text_for_test("丙的连着修改。")
    app.processEvents()
    window.submit_edit(2)
    window.flush_edits_now()
    _settle_save(window, app)

    assert rebuilds == [], "a one-segment save must not rebuild 10k delta rows"
    state = core.load_job_state(job_id)
    assert window._delta_model.previous_pair(0)["target"] == "甲的人工修改。"
    assert window._delta_model.previous_pair(2)["target"] == "丙的连着修改。"
    assert window._delta_model.rows[0].target == "甲的人工修改。"
    assert window._delta_model.rows[2].target == "丙的连着修改。"
    assert window._delta_model.rows[1].target == state["pairs"][1]["target"]
    from folith import word_count

    assert window._delta_model.counts.as_document_count(
    ) == word_count.document_count(workbench._rows)


def test_poll_during_an_inflight_save_does_not_trigger_a_second_projection():
    from folith.qt._workbench_poll import _WorkbenchPollMixin

    class _Fake:
        _current_job_id = "job"
        _open_request = None
        _edit_in_flight = True
        _edit_queue = []
        _state_load_in_flight = False
        _force_full_poll = False

        def _poll_workbench_full(self, **_kwargs):
            raise AssertionError("poll must wait for the save completion path")

    _WorkbenchPollMixin._poll_workbench(_Fake())
