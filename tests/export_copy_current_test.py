"""Current-copy export: one background build, progress, confirm reuse and writes."""
from __future__ import annotations

import os
import threading
import time

import pytest

from qt_client_window_test import (  # noqa: E402
    _pump, _seed_job_for_keyboard, _two_jobs,
)
import qt_client_window_test as _qt_window_test  # noqa: E402
from folith.qt.selftest import open_job_and_wait  # noqa: E402

from qt_client_window_test import shared_client as _shared_client  # noqa: E402,F401


@pytest.fixture(scope="module", name="client")
def client(_shared_client):  # noqa: F811
    return _shared_client


@pytest.fixture(autouse=True)
def _clear_failures(client):
    client["window"].failures.clear()
    yield


qt_app = _qt_window_test.qt_app


def _output_name(job_id, adapter, core, asset):
    state = adapter.load_state(job_id) or core.load_job_state(job_id) or {}
    return adapter.delivery_file_name(str(state.get("filename") or ""), asset)


def _wait_export(app, window, job_id, timeout=60):
    def settled():
        flow = getattr(window, "_export_copy_flow", None)
        return (flow is None or not getattr(flow, "active", False)) \
            and not window.runner.busy \
            and not window.workbench.operation_active(job_id)
    assert _pump(app, timeout, settled), "export did not finish"


def _tune_state(core, state, **overrides):
    config = core.normalize_delivery_config({
        "deliver_plain_docx": True,
        "deliver_bilingual_docx": True,
    })
    if overrides.pop("academic", False):
        config["deliver_academic_workspace"] = True
    state["delivery_config"] = config
    state.update(overrides)
    return state


def test_export_copy_builds_once_off_the_gui_thread(client, monkeypatch, tmp_path):
    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "export-once.docx",
                                    ["甲。", "乙。"])
    open_job_and_wait(window, job_id)
    target = tmp_path / "导出一次"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    notices: list = []
    monkeypatch.setattr(window, "_notice", lambda message, **kwargs: notices.append((message, kwargs)))
    monkeypatch.setattr(window, "_confirm", lambda *_a, **_k: pytest.fail("no conflict"))
    gui_thread = threading.get_ident()
    builds: list = []
    original = core.build_delivery_assets

    def counting_build(*args, **kwargs):
        builds.append(threading.get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "build_delivery_assets", counting_build)
    window.export_copy()
    _wait_export(app, window, job_id)
    assert len(builds) == 1, builds
    assert builds[0] != gui_thread, "delivery build ran on the GUI thread"
    assert (target / _output_name(job_id, adapter, core, "translation.docx")).is_file()
    assert window.failures == []
    assert any("已导出" in str(message) for message, _kwargs in notices), notices


def test_export_copy_conflict_confirms_and_reuses_the_single_build(client, monkeypatch, tmp_path):
    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "export-conflict.docx",
                                    ["甲。", "乙。"])
    open_job_and_wait(window, job_id)
    target = tmp_path / "导出冲突"
    target.mkdir()
    conflict = target / _output_name(job_id, adapter, core, "translation.docx")
    original_bytes = "用户自己的文件".encode("utf-8")
    conflict.write_bytes(original_bytes)
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    notices: list = []
    monkeypatch.setattr(window, "_notice", lambda message, **kwargs: notices.append((message, kwargs)))
    confirms: list = []
    monkeypatch.setattr(
        window, "_confirm",
        lambda title, message, **kwargs: confirms.append((title, message)) or True)
    gui_thread = threading.get_ident()
    builds: list = []
    original = core.build_delivery_assets

    def counting_build(*args, **kwargs):
        builds.append(threading.get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "build_delivery_assets", counting_build)
    window.export_copy()
    _wait_export(app, window, job_id)
    assert len(builds) == 1, builds
    assert builds[0] != gui_thread
    assert len(confirms) == 1 and "已有同名文件" in confirms[0][0], confirms
    assert conflict.name in confirms[0][1]
    assert conflict.read_bytes() != original_bytes
    assert window.failures == []
    assert any("已导出" in str(message) for message, _kwargs in notices), notices


def test_export_copy_cancel_overwrite_leaves_target_bytes_unchanged(client, monkeypatch, tmp_path):
    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "export-cancel.docx",
                                    ["甲。", "乙。"])
    open_job_and_wait(window, job_id)
    target = tmp_path / "导出取消"
    target.mkdir()
    conflict = target / _output_name(job_id, adapter, core, "translation.docx")
    conflict.write_text("保留用户文件", encoding="utf-8")
    (target / "已有.txt").write_bytes(b"existing bytes")
    before = {item.name: item.read_bytes() for item in target.iterdir()}
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    notices: list = []
    monkeypatch.setattr(window, "_notice", lambda message, **kwargs: notices.append((message, kwargs)))
    prompts: list = []
    monkeypatch.setattr(window, "_confirm",
                        lambda title, message, **kwargs: prompts.append(title) or False)
    window.export_copy()
    _wait_export(app, window, job_id)
    after = {item.name: item.read_bytes() for item in target.iterdir()}
    assert after == before, "cancel changed the target directory"
    assert len(prompts) == 1, prompts
    assert window.failures == []
    assert any("已取消" in str(message) for message, _kwargs in notices), notices


@pytest.mark.parametrize("case", ["report_review_required", "verbatim_only", "academic_empty"])
def test_export_copy_handles_oc4_optional_artifacts(client, monkeypatch, tmp_path, case):
    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, f"export-{case}.docx",
                                    ["甲。", "乙。"])
    state = core.load_job_state(job_id) or {}
    if case == "report_review_required":
        state = _tune_state(core, state, p3_md="# 报告\n\n正文", report_enabled=True,
                            report_status="review_required")
    elif case == "verbatim_only":
        state = _tune_state(
            core, state,
            extraction_report={"verbatim_blocks": [
                {"kind": "code", "text": "x = 1\n", "at": 0}]})
    else:
        state = _tune_state(core, state, academic=True)
    core.save_job_state(job_id, state)
    open_job_and_wait(window, job_id)
    target = tmp_path / f"导出-{case}"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    window.export_copy()
    _wait_export(app, window, job_id)
    assert window.failures == [], window.failures
    assert (target / _output_name(job_id, adapter, core, "translation.docx")).is_file()
    if case == "report_review_required":
        assert (target / _output_name(job_id, adapter, core, "report.md")).is_file()
        assert not (target / _output_name(job_id, adapter, core, "report.docx")).exists()
    elif case == "verbatim_only":
        assert (target / _output_name(job_id, adapter, core, "excluded_segments.md")).is_file()
        assert (target / _output_name(job_id, adapter, core, "excluded_segments.json")).is_file()
    else:
        assert not (target / _output_name(job_id, adapter, core,
                                          "academic_workspace.zip")).exists()


def test_export_copy_failure_hides_progress_and_reports_error(client, monkeypatch, tmp_path):
    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "export-fail.docx",
                                    ["甲。", "乙。"])
    open_job_and_wait(window, job_id)
    target = tmp_path / "导出失败"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")

    def boom(*_args, **_kwargs):
        raise RuntimeError("合成构建失败")

    monkeypatch.setattr(core, "build_delivery_assets", boom)
    window.export_copy()
    _wait_export(app, window, job_id)
    assert any("导出失败" in str(item.get("title") or "") for item in window.failures), window.failures
    assert any("合成构建失败" in str(item.get("message") or "") for item in window.failures)
    assert not window.workbench.operation_active(job_id)
    assert not window.workbench.progress.isVisible(), "export progress stayed visible after failure"


def test_seeded_jobs_with_the_same_text_are_separate_tasks(client, tmp_path):
    """共享窗口的用例靠它隔离：同样的正文连着建两次，也必须是两个任务。"""
    adapter, core = client["adapter"], client["core"]
    first = _seed_job_for_keyboard(adapter, core, tmp_path, "same-a.docx", ["甲。", "乙。"])
    second = _seed_job_for_keyboard(adapter, core, tmp_path, "same-b.docx", ["甲。", "乙。"])
    assert first != second


def test_notices_keep_the_progress_bar_as_the_task_state_left_it(client, tmp_path):
    """提示和保存状态只换文字：已完成的任务不冒出进度条，进行中的操作也不丢进度条。"""
    from folith.qt._workbench_save_projection import set_save_status

    window, adapter, core = client["window"], client["adapter"], client["core"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "notice-done.docx",
                                    ["甲。", "乙。"])
    open_job_and_wait(window, job_id)
    bench = window.workbench
    status = bench.run_status
    assert bench.task_started() and status.track.isHidden()

    bench.set_task_notice("导出失败 · 合成", error=True)
    assert status.line.text() == "导出失败 · 合成"
    assert status.track.isHidden() and status.percent.isHidden()

    set_save_status(bench, "正在保存…")
    assert status.track.isHidden() and status.percent.isHidden()
    set_save_status(bench, "")

    bench.begin_operation(job_id, "合成操作")
    try:
        bench.set_task_notice("一条提示")
        assert not status.track.isHidden()
    finally:
        bench.end_operation(job_id)
    assert status.track.isHidden()


def test_export_copy_write_failure_removes_temporary_file(client, monkeypatch, tmp_path):
    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "export-write-fail.docx",
                                    ["甲。", "乙。"])
    open_job_and_wait(window, job_id)
    target = tmp_path / "导出写失败"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    real_replace = os.replace

    def failing_replace(src, dst, *args, **kwargs):
        if str(dst).startswith(str(target)):
            raise OSError("模拟磁盘写满")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", failing_replace)
    window.export_copy()
    _wait_export(app, window, job_id)
    assert any("导出失败" in str(item.get("title") or "") for item in window.failures), window.failures
    assert any("模拟磁盘写满" in str(item.get("message") or "") for item in window.failures)
    leftovers = list(target.rglob("*")) if target.exists() else []
    assert leftovers == [], leftovers


def test_export_copy_progress_is_not_full_before_completion(client, monkeypatch, tmp_path):
    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "export-progress.docx",
                                    ["甲。", "乙。"])
    open_job_and_wait(window, job_id)
    target = tmp_path / "导出进度"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    original = core.build_delivery_assets

    def slow_build(*args, **kwargs):
        time.sleep(1.2)
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "build_delivery_assets", slow_build)
    window.export_copy()
    bench = window.workbench
    assert _pump(app, 10, lambda: bench.operation_active(job_id)
                 and bench.progress.value() > 0)
    track = bench.progress
    assert track.maximum() == 100 and 0 < track.value() < 100, (track.value(), track.maximum())
    assert bench.run_status.line.text() == "正在导出当前译文…"
    assert not bench.run_status.percent.isVisible()
    assert bench.run_status.percent.text() == ""
    _wait_export(app, window, job_id)
    assert window.failures == []


def test_export_copy_ignores_repeated_clicks(client, monkeypatch, tmp_path):
    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "export-repeat.docx",
                                    ["甲。", "乙。"])
    open_job_and_wait(window, job_id)
    target = tmp_path / "导出重复"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    builds: list = []
    original = core.build_delivery_assets

    def slow_build(*args, **kwargs):
        builds.append(threading.get_ident())
        time.sleep(0.5)
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "build_delivery_assets", slow_build)
    window.export_copy()
    window.export_copy()
    _wait_export(app, window, job_id)
    assert len(builds) == 1, builds
    assert window.failures == []


def test_export_copy_changed_translation_exports_start_version_with_note(client, monkeypatch, tmp_path):
    from docx import Document

    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "export-changing.docx",
                                    ["甲。"])
    open_job_and_wait(window, job_id)
    target = tmp_path / "导出改译"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    notices: list = []
    monkeypatch.setattr(window, "_notice", lambda message, **kwargs: notices.append((message, kwargs)))
    original = core.build_delivery_assets

    def build_then_edit(*args, **kwargs):
        bundle = original(*args, **kwargs)
        state = core.load_job_state(job_id) or {}
        state["pairs"][0]["target"] = "后来改的译文"
        core.save_job_state(job_id, state)
        return bundle

    monkeypatch.setattr(core, "build_delivery_assets", build_then_edit)
    window.export_copy()
    _wait_export(app, window, job_id)
    assert window.failures == []
    exported = target / _output_name(job_id, adapter, core, "translation.docx")
    texts = [p.text for p in Document(str(exported)).paragraphs if p.text.strip()]
    assert "T0" in texts and "后来改的译文" not in texts
    assert any("导出期间译文有改动" in str(message) for message, _kwargs in notices), notices


def test_export_copy_switch_task_writes_starting_task_and_notifies_it(client, monkeypatch, tmp_path):
    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_a, job_b = _two_jobs(client)
    target = tmp_path / "导出切换"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    notices: list = []
    monkeypatch.setattr(window, "_notice", lambda message, **kwargs: notices.append((message, kwargs)))
    original = core.build_delivery_assets

    def slow_build(*args, **kwargs):
        time.sleep(1.5)
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "build_delivery_assets", slow_build)
    open_job_and_wait(window, job_a)
    app.processEvents()
    window.export_copy()
    open_job_and_wait(window, job_b)
    app.processEvents()
    _wait_export(app, window, job_a)
    expected_a = _output_name(job_a, adapter, core, "translation.docx")
    expected_b = _output_name(job_b, adapter, core, "translation.docx")
    assert (target / expected_a).is_file()
    assert not (target / expected_b).exists()
    assert window.failures == []
    completion = [entry for entry in notices if "已导出" in str(entry[0])]
    assert completion and completion[-1][1].get("job_id") == job_a


def test_export_copy_long_export_reaches_full_before_hiding(client, monkeypatch, tmp_path):
    """B1: a long export must animate to 100% before the progress bar disappears."""
    import types
    from PySide6.QtCore import QTimer
    from folith.qt import current_export as current_export_module

    window, adapter, core, app = client["window"], client["adapter"], client["core"], client["app"]
    job_id = _seed_job_for_keyboard(adapter, core, tmp_path, "export-long.docx",
                                    ["甲。", "乙。"])
    open_job_and_wait(window, job_id)
    target = tmp_path / "导出长任务"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    clock = {"now": 0.0}
    monkeypatch.setattr(current_export_module, "time",
                        types.SimpleNamespace(monotonic=lambda: clock["now"]))
    original = core.build_delivery_assets
    started = threading.Event()
    release = threading.Event()

    def gated(*args, **kwargs):
        started.set()
        assert release.wait(15)
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "build_delivery_assets", gated)
    samples: list = []
    sampler = QTimer(window)
    sampler.setInterval(10)

    def sample():
        track = window.workbench.progress
        display = getattr(track, "display_value",
                          lambda: int(round(track._display_value)))()
        samples.append((track.isVisible(), display))

    sampler.timeout.connect(sample)
    sampler.start()
    try:
        window.export_copy()
        assert _pump(app, 10, started.is_set)
        clock["now"] = 10.0
        assert _pump(app, 5, lambda: window.workbench.progress.value() == 90)
        _pump(app, 0.35)
        assert window.workbench.progress.value() == 90
        release.set()
        _wait_export(app, window, job_id)
    finally:
        release.set()
        sampler.stop()
    visible_displays = [display for visible, display in samples if visible]
    assert visible_displays, samples
    assert max(visible_displays) == 100, visible_displays


def test_export_copy_switch_task_keeps_other_task_progress(client, monkeypatch, tmp_path):
    """N1: finishing export A must not touch B's own operation progress."""
    window, core, app = client["window"], client["core"], client["app"]
    job_a, job_b = _two_jobs(client)
    target = tmp_path / "导出切换进度"
    monkeypatch.setattr(window, "_choose_directory", lambda _title: str(target))
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    original = core.build_delivery_assets
    started = threading.Event()
    release = threading.Event()

    def gated(job_id, *args, **kwargs):
        if job_id == job_a:
            started.set()
            assert release.wait(15)
        return original(job_id, *args, **kwargs)

    monkeypatch.setattr(core, "build_delivery_assets", gated)
    open_job_and_wait(window, job_a)
    app.processEvents()
    window.export_copy()
    assert _pump(app, 10, started.is_set)
    open_job_and_wait(window, job_b)
    app.processEvents()
    window.timer.stop()
    bench = window.workbench
    bench.begin_operation(job_b, "别的操作")
    bench.set_operation_progress(job_b, 40, 100)
    app.processEvents()
    assert bench.operation_active(job_b)
    assert bench.progress.isVisible()
    assert bench.run_status.percent.isVisible()
    assert bench.run_status.percent.text() == "40%"
    assert bench.run_status.line.text() == "别的操作"
    release.set()
    _wait_export(app, window, job_a)
    app.processEvents()
    assert bench.operation_active(job_b)
    assert bench.progress.isVisible()
    assert bench.run_status.percent.isVisible()
    assert bench.run_status.percent.text() == "40%"
    assert bench.run_status.line.text() == "别的操作"
    bench.end_operation(job_b)
