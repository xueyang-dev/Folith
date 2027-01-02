"""活动页：任务卡住或失败时，用户能看到最近发生了什么。

旧界面有"运行抽屉"；Qt 原来只有诊断包。这里钉住：

* 原始事件被折叠成人话，重复的相邻事件合并为最新一条；
* 失败事件被标成失败；响应预览之类的传输载荷不进界面；
* 事件日志没变就不重读（轮询每秒一次）；
* 面板在没有记录时给出说明，有记录时滚到最新。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

import core  # noqa: E402
from folith import runtime_events_view as events_view  # noqa: E402
from folith.qt import adapter  # noqa: E402


def _event(name, message="", at="2026-10-10T08:00:00+00:00", **extra):
    return {"event": name, "message": message, "timestamp": at,
            "visibility": "user", **extra}


def test_exact_events_and_keywords_become_sentences():
    assert events_view.event_label(_event("job_completed")) == "任务已完成"
    assert events_view.event_label(_event("x", "【文档】排版解析完成，共 12 段")) \
        == "完成排版解析与段落重建"
    assert events_view.event_label(_event("x", "【术语】你好")) == "你好"


def test_transport_payload_is_cut_from_labels():
    label = events_view.event_label(_event(
        "x", "批次失败 响应预览：{\"secret\": \"sk-should-not-show\"}"))
    assert "sk-should-not-show" not in label and "响应预览" not in label


def test_consecutive_duplicates_collapse_and_failures_are_marked():
    rows = events_view.activity_rows([
        _event("llm_request_started"), _event("llm_request_started"),
        _event("llm_response_received"), _event("job_failed")])
    assert [r["label"] for r in rows] == ["已发送模型请求", "已收到模型响应", "任务运行失败"]
    assert [r["status"] for r in rows] == ["running", "completed", "failed"]


def test_unlabelled_events_are_skipped():
    assert events_view.activity_rows([_event("x", "")]) == []


@pytest.fixture()
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "activity000000001"
    core.save_job_state(job_id, core.new_job_state("activity.docx"))
    return job_id


def _write_events(job_id, events):
    path = core.runtime_events_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n",
                    encoding="utf-8")


def test_adapter_reads_only_user_visible_events(job):
    _write_events(job, [
        _event("llm_request_started"),
        {"event": "debug_probe", "message": "内部细节", "visibility": "technical",
         "timestamp": "2026-10-10T08:00:01+00:00"},
        _event("job_completed")])
    labels = [r["label"] for r in adapter.activity_events(job)]
    assert "内部细节" not in labels
    assert labels == ["已发送模型请求", "任务已完成"]


def test_missing_log_is_empty_not_an_error(job):
    assert adapter.activity_events(job) == []
    assert adapter.activity_signature(job) == "missing"


def test_signature_changes_when_the_log_grows(job):
    _write_events(job, [_event("llm_request_started")])
    first = adapter.activity_signature(job)
    _write_events(job, [_event("llm_request_started"), _event("job_completed")])
    assert adapter.activity_signature(job) != first


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_panel_shows_an_empty_hint_then_the_timeline(qapp):
    from folith.qt.activity_panel import ActivityPanel

    panel = ActivityPanel()
    assert not panel.empty.isHidden() and panel.list.isHidden()
    panel.set_rows([{"status": "completed", "label": "任务已完成", "timestamp": "08:00:00"},
                    {"status": "failed", "label": "任务运行失败", "timestamp": "08:01:00"}],
                   signature="s1")
    assert panel.empty.isHidden() and not panel.list.isHidden()
    assert panel.signature() == "s1"
    assert panel.texts()[0].startswith("✓") and panel.texts()[1].startswith("✕")


def _pump_activity(app, bench, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        loader = getattr(bench, "_activity_loader", None)
        if loader is None or not loader.busy:
            app.processEvents()
            return
        time.sleep(0.005)
    raise AssertionError("activity background read did not finish")


def test_workbench_rereads_only_when_the_log_changes(qapp, job, monkeypatch):
    from folith.qt import views

    _write_events(job, [_event("llm_request_started")])
    bench = views.WorkbenchView()
    state = adapter.load_state(job)
    bench.load(job, adapter.EngineConfig(target_lang="简体中文"), state,
               adapter.segment_rows(job, state), [])
    _pump_activity(qapp, bench)
    assert len(bench.activity_panel.texts()) == 1
    calls = []
    original = adapter.activity_events
    monkeypatch.setattr(adapter, "activity_events",
                        lambda *a, **k: calls.append(1) or original(*a, **k))
    bench.apply(job, state, adapter.segment_rows(job, state), {}, [])
    _pump_activity(qapp, bench)
    assert calls == [], "日志没变不应重读"
    _write_events(job, [_event("llm_request_started"), _event("job_completed")])
    bench.apply(job, state, adapter.segment_rows(job, state), {}, [])
    _pump_activity(qapp, bench)
    assert calls == [1] and len(bench.activity_panel.texts()) == 2


def test_activity_read_is_background_and_stale_result_cannot_overwrite_newer(
        qapp, job, monkeypatch):
    from folith.qt import views

    _write_events(job, [_event("llm_request_started")])
    bench = views.WorkbenchView()
    state = adapter.load_state(job)
    bench.load(job, adapter.EngineConfig(target_lang="简体中文"), state,
               adapter.segment_rows(job, state), [])
    _pump_activity(qapp, bench)

    gui = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    calls = []
    real = adapter.activity_events

    def slow(*args, **kwargs):
        calls.append(threading.get_ident())
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(adapter, "activity_events", slow)
    _write_events(job, [_event("llm_request_started"), _event("job_completed")])
    bench.apply(job, state, adapter.segment_rows(job, state), {}, [])
    assert entered.wait(2), "activity read should run on a worker"
    assert calls == [calls[0]] and calls[0] != gui

    # A newer save/log revision lands while the old read is still in flight.
    _write_events(job, [_event("llm_request_started"), _event("job_completed"),
                        _event("llm_request_started")])
    bench.apply(job, state, adapter.segment_rows(job, state), {}, [])
    release.set()
    _pump_activity(qapp, bench)
    assert len(calls) == 2 and all(tid != gui for tid in calls)
    assert len(bench.activity_panel.texts()) == 3
    assert bench.activity_panel.signature() == f"{job}|{adapter.activity_signature(job)}"


def test_task_switch_drops_an_inflight_activity_result(qapp, job, monkeypatch):
    from folith.qt import views

    other = "activity000000002"
    core.save_job_state(other, core.new_job_state("other.docx"))
    _write_events(job, [_event("llm_request_started")])
    _write_events(other, [_event("job_completed")])
    bench = views.WorkbenchView()
    config = adapter.EngineConfig(target_lang="简体中文")
    state = adapter.load_state(job)
    bench.load(job, config, state, adapter.segment_rows(job, state), [])
    _pump_activity(qapp, bench)
    assert len(bench.activity_panel.texts()) == 1

    entered, release = threading.Event(), threading.Event()
    gui = threading.get_ident()
    calls = []
    real = adapter.activity_events

    def slow(*args, **kwargs):
        calls.append(threading.get_ident())
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(adapter, "activity_events", slow)
    _write_events(job, [_event("llm_request_started"), _event("job_completed")])
    bench.apply(job, state, adapter.segment_rows(job, state), {}, [])
    assert entered.wait(2)
    assert calls[0] != gui

    other_state = adapter.load_state(other)
    bench.load(other, config, other_state, adapter.segment_rows(other, other_state), [])
    assert bench.activity_panel.texts() == []
    release.set()
    _pump_activity(qapp, bench)
    assert calls and all(tid != gui for tid in calls)
    assert bench.activity_panel.signature().startswith(f"{other}|")
    texts = bench.activity_panel.texts()
    assert len(texts) == 1 and "任务已完成" in texts[0]


def test_reveal_signal_carries_the_job_id(qapp, job):
    from folith.qt import views

    bench = views.WorkbenchView()
    state = adapter.load_state(job)
    bench.load(job, adapter.EngineConfig(target_lang="简体中文"), state,
               adapter.segment_rows(job, state), [])
    seen = []
    bench.revealLogRequested.connect(seen.append)
    bench.activity_panel.log_button.click()
    assert seen == [job]


def test_wrapped_text_keeps_its_own_column(qapp):
    """换行后的说明从说明那一列开始，不退回标记下面。"""
    from PySide6.QtWidgets import QStyleOptionViewItem

    from folith.qt.activity_panel import ActivityPanel

    panel = ActivityPanel()
    panel.resize(360, 240)
    panel.set_rows([{"status": "warning", "timestamp": "02:15:30",
                     "label": "第 9 页：服务商超时，正在重试 2/2（连接：示例中转站 · demo-model）" * 2},
                    {"status": "completed", "timestamp": "02:15:31", "label": "任务已完成"}])
    panel.show()
    qapp.processEvents()
    delegate, index = panel.list.itemDelegate(), panel.list.model().index(0, 0)
    tall = panel.list.visualItemRect(panel.list.item(0)).height()
    assert tall > panel.list.visualItemRect(panel.list.item(1)).height()
    # 标记、时间那两列在第二行起必须是空的。
    option = QStyleOptionViewItem()
    delegate.initStyleOption(option, index)
    start, _room = delegate._columns(option.fontMetrics, panel.list.viewport().width())
    image = panel.list.viewport().grab().toImage()
    ratio = image.devicePixelRatio()
    rect = panel.list.visualItemRect(panel.list.item(0))
    top = rect.y() + delegate.PAD + option.fontMetrics.height() + 6
    blank = {image.pixel(int(x * ratio), int(y * ratio))
             for x in range(0, start - 4) for y in range(top, rect.bottom())}
    assert len(blank) == 1
    panel.close()


def test_retry_is_not_shown_as_done_and_operation_codes_stay_in_the_tooltip(qapp):
    from folith import runtime_events_view
    from folith.qt.activity_panel import ActivityPanel

    assert runtime_events_view.message_status(
        "progress", "第 9 页：服务商超时，正在重试 2/2") == "warning"
    row = {"role_event": True, "role": "translator", "status": "running",
           "role_status": "running", "operation": "translation", "timestamp": "02:15:28"}
    panel = ActivityPanel()
    panel.set_rows([row, dict(row)])
    assert len(panel.texts()) == 1 and "translation" not in panel.texts()[0]
    assert "translation" in panel.list.item(0).toolTip()


def test_status_group_is_as_wide_as_its_text_and_holds_still_while_open(qapp):
    from folith.qt.status_widgets import RunStatusGroup

    group = RunStatusGroup()
    group.set_state(tone="running", line="翻译进行中")
    short = group.maximumWidth()
    assert short < group.MAX_WIDTH
    group.setProperty("tethered", True)
    group.set_state(tone="running", line="翻译进行中，正在等待服务商返回结果")
    assert group.maximumWidth() == short
    group.setProperty("tethered", False)
    assert group.maximumWidth() > short
