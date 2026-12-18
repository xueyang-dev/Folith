"""#1009 / OC-222: window save-done race after deletion cannot resurrect a job."""
from __future__ import annotations

import json
import time

import core
from folith.qt import adapter
from qt_client_window_test import _pump, client, qt_app  # noqa: F401
from qt_save_edit_background_1009_test import _open, _seed_job, _settle_save


def test_window_save_done_after_delete_keeps_saved_signature_and_no_resurrect(
        client, monkeypatch):  # noqa: F811
    app = client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    window.timer.stop()
    real_submit = adapter.submit_edit
    deletions = []

    def save_then_delete(*args, **kwargs):
        result = real_submit(*args, **kwargs)
        if not deletions:
            # Delete after the core transaction released its state lock but
            # before the GUI's done callback adopts the returned state.
            core.delete_job(job_id)
            deletions.append(True)
        return result

    monkeypatch.setattr(adapter, "submit_edit", save_then_delete)
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("甲第一次修改。")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 20, lambda: not window.edits_pending())
    app.processEvents()
    # The done callback uses the signature captured inside the save
    # transaction, not a fresh stat that would have become "missing".
    assert deletions == [True]
    assert window._cached_signature != "missing"
    assert not core.job_dir(job_id).exists()

    # A later save must fail and must not recreate the deleted task directory.
    workbench.set_editor_text_for_test("甲第二次修改。")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 20, lambda: not window.edits_pending())
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        app.processEvents()
        if core.job_dir(job_id).exists():
            break
        time.sleep(0.01)
    assert not core.job_dir(job_id).exists()
    assert window.failures


def test_window_cached_state_hint_is_not_mutated_in_place(client):  # noqa: F811
    app = client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    workbench = _open(client, job_id)
    window = client["window"]
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("甲第一次修改。")
    window.submit_edit(0)
    window.flush_edits_now()
    _settle_save(window, app)
    cached = window._cached_state
    before = json.loads(json.dumps(cached, ensure_ascii=False, sort_keys=True))

    workbench.select_segment(1)
    workbench.set_editor_text_for_test("乙第一次修改。")
    window.submit_edit(1)
    window.flush_edits_now()
    _settle_save(window, app)

    # The state object handed to adapter.submit_edit as the bound hint was
    # never edited in place; the save produced a new cached snapshot instead.
    assert json.loads(json.dumps(cached, ensure_ascii=False, sort_keys=True)) == before
    assert [pair["target"] for pair in cached["pairs"]] == ["甲第一次修改。", "译文1"]
    assert [pair["target"] for pair in window._cached_state["pairs"]] == [
        "甲第一次修改。", "乙第一次修改。"]
