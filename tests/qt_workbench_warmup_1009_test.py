"""OC-271 / #1009: background warm-up after open is cancellable and makes saves hot."""
from __future__ import annotations

import threading
import time

from qt_client_window_test import _pump, client, qt_app  # noqa: F401
from qt_save_edit_background_1009_test import _seed_job
from folith import incremental_delivery as inc
from folith.qt.selftest import open_job_and_wait


def _wait_open_and_warmup(window, app, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if (not window._open_request
                and not getattr(window, "_warmup_in_flight", False)
                and not window._state_load_in_flight):
            app.processEvents()
            return
        time.sleep(0.005)
    raise AssertionError("open/warm-up did not finish")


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


def test_open_warms_validation_cache_off_thread_without_writing_state(client, monkeypatch):  # noqa: F811
    adapter, core, app = client["adapter"], client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。", "丙。"])
    window = client["window"]
    window.timer.stop()
    before = core.job_state_path(job_id).read_bytes()
    signature = adapter.state_signature(job_id)
    gui = threading.get_ident()
    calls: list[tuple[int, dict]] = []
    real_validate = inc.validate_delivery_translation_state_incremental

    def spy_validate(*args, **kwargs):
        result = real_validate(*args, **kwargs)
        calls.append((threading.get_ident(), inc.last_run_stats()))
        return result

    monkeypatch.setattr(inc, "validate_delivery_translation_state_incremental", spy_validate)
    window.open_job(job_id)
    _wait_open_and_warmup(window, app)

    assert inc.cache_path(job_id).is_file()
    assert core.job_state_path(job_id).read_bytes() == before
    assert adapter.state_signature(job_id) == signature
    assert inc.CACHE_KEY not in window._cached_state
    assert inc.CACHE_KEY not in core.load_job_state(job_id)

    workbench = window.workbench
    assert workbench._delivery_preview["can_deliver"] is True
    assert workbench.deliver_button.isEnabled() is True

    workbench.select_segment(0)
    workbench.set_editor_text_for_test("甲的人工修改。")
    window.submit_edit(0)
    window.flush_edits_now()
    _settle_save(window, app)
    assert any(tid != gui and stats.get("cache_hit") is True
               and stats.get("segments_revalidated") == 1
               for tid, stats in calls), calls
    assert core.load_job_state(job_id)["pairs"][0]["target"] == "甲的人工修改。"


def _block_warmup(monkeypatch, target_job: str):
    entered, cancel_seen, release = (threading.Event(), threading.Event(),
                                     threading.Event())
    real = inc.warm_delivery_validation_cache

    def gate(state, *, job_id=None, should_cancel=None, **kwargs):
        if job_id != target_job:
            return real(state, job_id=job_id, should_cancel=should_cancel, **kwargs)
        entered.set()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if should_cancel is not None and should_cancel():
                cancel_seen.set()
                return None
            if release.is_set():
                break
            time.sleep(0.01)
        return real(state, job_id=job_id, should_cancel=should_cancel, **kwargs)

    monkeypatch.setattr(inc, "warm_delivery_validation_cache", gate)
    return entered, cancel_seen, release


def test_switching_job_cancels_background_warmup(client, monkeypatch):  # noqa: F811
    app = client["app"]
    job_a = _seed_job(client, ["A 一。", "A 二。"])
    job_b = _seed_job(client, ["B 一。", "B 二。"], name="warm-b.docx")
    window = client["window"]
    window.timer.stop()
    entered, cancel_seen, release = _block_warmup(monkeypatch, job_a)
    open_job_and_wait(window, job_a, wait_warmup=False)
    assert _pump(app, 10, entered.is_set)
    # The workbench is interactive while the warm-up is held.
    assert window.workbench.isEnabled()
    assert window.workbench.select_segment(0)
    window.workbench.set_editor_text_for_test("A 一临时编辑")
    assert window.workbench.target_edit.toPlainText() == "A 一临时编辑"

    window.open_job(job_b)
    assert _pump(app, 10, cancel_seen.is_set)
    release.set()
    assert _pump(app, 15, lambda: window._current_job_id == job_b
                 and not window._open_request
                 and not getattr(window, "_warmup_in_flight", False))
    assert window.workbench.job_id == job_b
    assert window._cached_state["filename"] == "warm-b.docx"


def test_deleting_job_cancels_background_warmup(client, monkeypatch):  # noqa: F811
    core, app = client["core"], client["app"]
    job_id = _seed_job(client, ["删 一。", "删 二。"], name="warm-delete.docx")
    window = client["window"]
    window.timer.stop()
    entered, cancel_seen, release = _block_warmup(monkeypatch, job_id)
    open_job_and_wait(window, job_id, wait_warmup=False)
    assert _pump(app, 10, entered.is_set)
    assert window.delete_jobs([job_id]) is True
    assert _pump(app, 15, lambda: cancel_seen.is_set() and not window._delete_in_flight)
    release.set()
    assert not getattr(window, "_warmup_in_flight", False)
    assert not core.job_dir(job_id).exists()


def test_closing_window_cancels_background_warmup(client, monkeypatch):  # noqa: F811
    app = client["app"]
    job_id = _seed_job(client, ["关 一。", "关 二。"], name="warm-close.docx")
    window = client["window"]
    window.timer.stop()
    entered, cancel_seen, release = _block_warmup(monkeypatch, job_id)
    open_job_and_wait(window, job_id, wait_warmup=False)
    assert _pump(app, 10, entered.is_set)
    window._closing_accepted = True
    window.close()
    assert _pump(app, 5, cancel_seen.is_set)
    release.set()
    assert not getattr(window, "_warmup_in_flight", False)


def test_first_save_waits_for_inflight_warmup_then_hits_the_cache(client, monkeypatch):  # noqa: F811
    adapter, app = client["adapter"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"], name="warm-early-save.docx")
    window = client["window"]
    window.timer.stop()
    entered, cancel_seen, release = _block_warmup(monkeypatch, job_id)
    calls: list[int] = []
    real_submit = adapter.submit_edit

    def spy_submit(job, index, text, **kwargs):
        calls.append(index)
        return real_submit(job, index, text, **kwargs)

    monkeypatch.setattr(adapter, "submit_edit", spy_submit)
    stats: list[dict] = []
    real_validate = inc.validate_delivery_translation_state_incremental

    def spy_validate(*args, **kwargs):
        result = real_validate(*args, **kwargs)
        stats.append(inc.last_run_stats())
        return result

    monkeypatch.setattr(inc, "validate_delivery_translation_state_incremental", spy_validate)
    open_job_and_wait(window, job_id, wait_warmup=False)
    assert _pump(app, 10, entered.is_set)

    workbench = window.workbench
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("甲先保存。")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 1, lambda: "正在保存" in workbench.save_state_label.text())
    assert calls == [], "save must wait for the in-flight warm-up instead of racing it"
    release.set()
    assert _pump(app, 20, lambda: not window.edits_pending()
                 and not getattr(window, "_warmup_in_flight", False)
                 and not window._state_load_in_flight
                 and not getattr(window, "_save_projection_in_flight", False))
    assert calls == [0]
    assert any(item.get("cache_hit") is True and item.get("segments_revalidated") == 1
               for item in stats), stats
