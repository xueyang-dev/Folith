"""OC-353 / #456: Windows replacement of ``translation_memory.json``.

The W-117 round-5 save failed in the TM atomic replacement (WinError 5).  The
TM writer used a plain ``Path.replace`` without the Windows retry contract, and
TM readers bypassed ``shared_text_reader`` so a concurrent read held the
destination open without delete sharing.  A human edit also does two TM writes
(discard the old entry, promote the new one); concurrent writers must never
share one fixed staging file.
"""
from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import threading
import time

import pytest

import core
from folith.storage import atomic_file
from qt_client_window_test import _pump, client, qt_app  # noqa: F401
from qt_save_edit_background_1009_test import _seed_job
from folith.qt.selftest import open_job_and_wait


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    core.reset_tm_dir_cache()
    yield tmp_path
    core.reset_tm_dir_cache()


def _winerror(code=5, message="sharing violation"):
    error = PermissionError(errno.EACCES, message)
    error.winerror = code
    return error


def _record(source):
    return core.tm_record(source, "简体中文")


def test_load_tm_reads_through_the_shared_reader(isolated, monkeypatch):
    """A reader that does not grant FILE_SHARE_DELETE blocks ReplaceFileW."""
    path = core.tm_path("shared-reader")
    source = "The shared reader."
    payload = json.dumps({
        core.tm_scope_key("简体中文", source): _record("共享读取。"),
    }, ensure_ascii=False).encode("utf-8")
    calls = []

    def read_shared_bytes(target):
        calls.append(target)
        return payload

    monkeypatch.setattr(atomic_file, "read_shared_bytes", read_shared_bytes)
    loaded = core.load_tm("shared-reader")
    assert calls == [path]
    assert loaded[core.tm_scope_key("简体中文", source)]["target"] == "共享读取。"


def test_load_tm_retries_a_transient_windows_sharing_violation(
        isolated, monkeypatch):
    source = "Retried reader."
    payload = json.dumps({
        core.tm_scope_key("简体中文", source): _record("重试读取。"),
    }, ensure_ascii=False).encode("utf-8")
    outcomes = [_winerror(32), payload]
    sleeps = []

    @contextlib.contextmanager
    def reader(path, mode, encoding=None):
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        yield io.BytesIO(outcome)

    monkeypatch.setattr(atomic_file, "_WINDOWS", True)
    monkeypatch.setattr(atomic_file, "_read_seen", set())
    monkeypatch.setattr(atomic_file, "_shared_reader", reader)
    monkeypatch.setattr(atomic_file.time, "sleep", sleeps.append)
    loaded = core.load_tm("retry-reader")
    assert loaded[core.tm_scope_key("简体中文", source)]["target"] == "重试读取。"
    assert sleeps == [0.005]


def test_save_tm_uses_the_retrying_windows_replace(isolated, monkeypatch):
    source = "Retried writer."
    key = core.tm_scope_key("简体中文", source)
    core.save_tm({key: _record("旧译文。")}, "retry-writer")
    destination = core.tm_path("retry-writer")
    calls = []
    sleeps = []

    def replace_after_readers_release(tmp, target):
        calls.append(tmp)
        if len(calls) < 3:
            raise _winerror(5)
        os.replace(tmp, target)

    monkeypatch.setattr(atomic_file, "_WINDOWS", True)
    monkeypatch.setattr(atomic_file, "_shared_reader",
                        lambda path, mode, encoding=None: open(
                            path, mode, encoding=encoding))
    monkeypatch.setattr(atomic_file, "_replace_once", replace_after_readers_release)
    monkeypatch.setattr(atomic_file.time, "sleep", sleeps.append)
    core.save_tm({key: _record("新译文。")}, "retry-writer")
    assert len(calls) == 3
    assert sleeps == [0.01, 0.02]
    monkeypatch.setattr(atomic_file, "_WINDOWS", False)
    assert core.load_tm("retry-writer")[key]["target"] == "新译文。"
    assert not list(destination.parent.glob("*.tmp"))


def test_concurrent_tm_writers_use_distinct_staging_files_and_keep_valid_json(
        isolated, monkeypatch):
    """Two overlapping writers must not share the old fixed ``.json.tmp`` path."""
    barrier = threading.Barrier(2)
    staged = []
    lock = threading.Lock()
    real_write = core._write_tm_bytes

    def paused_write(path, payload):
        with lock:
            staged.append(path)
        barrier.wait(timeout=5)
        real_write(path, payload)

    monkeypatch.setattr(core, "_write_tm_bytes", paused_write)
    monkeypatch.setattr(
        core._job_lock, "exclusive",
        lambda *args, **kwargs: contextlib.nullcontext())
    entries = [
        {core.tm_scope_key("简体中文", f"Writer {index}."): _record(f"写者 {index}。")}
        for index in (1, 2)
    ]
    errors = []

    def save(value):
        try:
            core.save_tm(value)
        except BaseException as exc:  # noqa: BLE001 - asserted below
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(value,)) for value in entries]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(staged) == 2
    assert len(set(staged)) == 2, f"writers shared a staging file: {staged}"
    payload = json.loads(core.tm_path(None).read_text(encoding="utf-8"))
    assert payload in entries
    assert not list(core.tm_path(None).parent.glob("*.tmp"))


def test_failed_tm_replace_after_state_save_keeps_the_human_edit(isolated, monkeypatch):
    job = "tm-failed-edit"
    state = core.new_job_state("tm-failed-edit.docx")
    state.update(
        paras=["The committee approved the budget."],
        pairs=[{"source": "The committee approved the budget.",
                "target": "旧译文。", "reviewed": False}],
        p1_done=True, p2_done=True, target_lang="简体中文", use_tm=True)
    core.save_job_state(job, state)

    def fail_tm(_tm, _project_id=None):
        raise _winerror(5, "translation_memory.json.tmp -> translation_memory.json")

    monkeypatch.setattr(core, "save_tm", fail_tm)
    with pytest.raises(OSError):
        core.save_translation_edit(job, 0, "新译文。")
    # State is written before TM by contract (#109); the edit is not lost.
    assert core.load_job_state(job)["pairs"][0]["target"] == "新译文。"


def test_tm_replace_failure_is_reported_and_keeps_editor_text(
        client, monkeypatch):  # noqa: F811
    core, app = client["core"], client["app"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    window = client["window"]
    open_job_and_wait(window, job_id)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        app.processEvents()
        if not window._state_load_in_flight and window._cached_models is not None:
            break
        time.sleep(0.005)
    window.timer.stop()
    workbench = window.workbench

    def failing_tm(_tm, _project_id=None):
        raise _winerror(5, "translation_memory.json.tmp -> translation_memory.json")

    monkeypatch.setattr(core, "save_tm", failing_tm)
    monkeypatch.setattr(window, "_offer_repetitions", lambda *a, **k: None)
    workbench.select_segment(0)
    workbench.set_editor_text_for_test("不能丢的修改。")
    window.submit_edit(0)
    window.flush_edits_now()
    assert _pump(app, 20, lambda: bool(window.failures)
                 and not window.edits_pending())

    assert any("translation_memory.json" in item.get("message", "")
               for item in window.failures)
    assert workbench.target_edit.toPlainText() == "不能丢的修改。"
    assert "保存失败" in workbench.segment_status.text()
    # The state save already landed before the TM promotion failed.
    assert core.load_job_state(job_id)["pairs"][0]["target"] == "不能丢的修改。"
    drafts = core.load_translation_drafts(job_id)
    assert any(item.get("text") == "不能丢的修改。" for item in drafts.values())
