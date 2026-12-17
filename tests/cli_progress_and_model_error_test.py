"""CLI 进度、运行连接与模型失败原因（#1016，0.8.8 rc.2）。

* 引擎不维护整体单元数时，status/show 用当前阶段的段数；已完成任务显示满格；
  都拿不到时人读输出写「进度：未知」，不出现 None。
* 模型请求失败时，运行状态记下结构化诊断（状态码/错误码/错误类），
  原始异常文本不落盘；下一次成功即清除。
* show 显示任务实际跑过的连接；--events 在失败原因变化时发一条 warning。
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from folith.application import inspection  # noqa: E402
from folith.application.read_models import JobRuntimeView  # noqa: E402
from folith.cli import entry  # noqa: E402
from folith.engine.runtime_telemetry import _RuntimeTelemetryCoalescer  # noqa: E402


class _Summary:
    def __init__(self, segment_count=0):
        self.segment_count = segment_count


def _runtime(status="running", done=None, total=None, payload=None):
    return JobRuntimeView(
        job_id="job-1", status=status, status_label=status, stage="", progress_done=done,
        progress_total=total, message="", detail="", available_actions=(),
        primary_action=None, error="", retryable=False, updated_at=None,
        payload=payload or {})


# ---------------------------------------------------------------- 进度

def test_progress_prefers_the_engine_overall_counts():
    view = inspection._runtime_progress(_runtime(done=3, total=4), _Summary(10))
    assert view == {"done": 3, "total": 4, "percent": 75}


def test_progress_falls_back_to_the_current_stage():
    runtime = _runtime(payload={"stage_progress": {"completed": 240, "total": 1684, "unit": "段"}})
    view = inspection._runtime_progress(runtime, _Summary(1684))
    assert view == {"done": 240, "total": 1684, "percent": 14}


def test_completed_job_is_full_even_without_unit_counts():
    view = inspection._runtime_progress(_runtime(status="completed"), _Summary(12))
    assert view == {"done": 12, "total": 12, "percent": 100}


def test_unknown_progress_stays_null_and_reads_as_unknown():
    view = inspection._runtime_progress(_runtime(payload={"stage_progress": {}}), _Summary(0))
    assert view == {"done": None, "total": None, "percent": None}
    text = entry._render_status({"job_id": "job-1", "status": "running", "progress": view})
    assert "进度：未知" in text
    assert "None/None" not in text


# ---------------------------------------------------------------- 失败原因

class RecordingWriter:
    def __init__(self):
        self.calls = []

    def __call__(self, job_id, **changes):
        self.calls.append(changes)

    @property
    def last(self):
        return self.calls[-1] if self.calls else {}


def test_failure_records_the_diagnostic_and_success_clears_it():
    writer = RecordingWriter()
    coalescer = _RuntimeTelemetryCoalescer("job-e", flush_interval=0.0, writer=writer)
    try:
        coalescer.request_started(purpose="正在翻译第 1–3 段")
        coalescer.request_failed(error="class=quota; http=429; code=rate_limit; error=RateLimitError",
                                 purpose="正在翻译第 1–3 段")
        assert writer.last["event_name"] == "llm_request_failed"
        assert writer.last["last_model_error"].startswith("class=quota; http=429")
        assert "http=429" in writer.last["event"]
        coalescer.request_started(purpose="正在翻译第 4–6 段")
        coalescer.request_finished(purpose="正在翻译第 4–6 段")
        assert writer.last["last_model_error"] == ""
    finally:
        coalescer.close()


def test_call_llm_failure_persists_only_the_structured_detail(tmp_path, monkeypatch):
    import core
    from folith.engine import runtime_telemetry

    writer = RecordingWriter()
    coalescer = _RuntimeTelemetryCoalescer("job-c", flush_interval=0.0, writer=writer)
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "_runtime_worker_job_id", lambda: "job-c")
    monkeypatch.setattr(core, "_runtime_pause_checkpoint", lambda job: None)
    monkeypatch.setattr(core, "_runtime_cancel_requested", lambda job: False)
    monkeypatch.setattr(core, "_runtime_telemetry_coalescer", lambda job: coalescer)
    monkeypatch.setattr(runtime_telemetry, "_runtime_telemetry_coalescer", lambda job: coalescer)
    monkeypatch.setattr(core.trace, "get_active_run", lambda *args, **kwargs: None)

    def fail(*args, **kwargs):
        raise RuntimeError("raw provider text with the user's sentence")

    monkeypatch.setattr(core, "_call_llm_transport", fail)
    try:
        coalescer.request_started(purpose="正在翻译第 1–3 段")
        with pytest.raises(RuntimeError):
            core.call_llm("DeepSeek", "k", "m", "s", "u")
    finally:
        coalescer.close()
    failed = [call for call in writer.calls if call.get("event_name") == "llm_request_failed"]
    assert failed, "a failed request must be recorded"
    detail = failed[-1]["last_model_error"]
    assert "error=RuntimeError" in detail
    assert "raw provider text" not in detail
    assert "raw provider text" not in failed[-1]["event"]


def test_status_and_show_print_the_failure_and_the_run_connection():
    runtime = _runtime(payload={
        "runtime": {"last_model_error": "class=balance; http=402; error=APIStatusError"},
        "active_connection": {"label": "DeepSeek · deepseek-flash"},
    })
    error = inspection._last_model_error(runtime)
    assert error == "class=balance; http=402; error=APIStatusError"
    assert inspection._active_connection(runtime) == "DeepSeek · deepseek-flash"
    assert inspection._last_model_error(_runtime()) is None
    assert inspection._active_connection(_runtime()) is None

    status = entry._render_status({"job_id": "job-1", "status": "running",
                                   "progress": {"done": 1, "total": 2, "percent": 50},
                                   "last_model_error": error})
    assert "进度：1/2（50%）" in status
    assert "最近一次模型请求失败：class=balance; http=402" in status

    show = entry._render_show({"job_id": "job-1", "summary": {"filename": "a.pdf"},
                               "status": "failed", "active_connection": "DeepSeek · deepseek-flash",
                               "last_model_error": error})
    assert "运行连接：DeepSeek · deepseek-flash" in show
    assert "最近一次模型请求失败" in show


def test_events_warn_once_per_new_failure(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    events = entry._JsonlEvents("run", job_id="job-1")
    base = {"job_id": "job-1", "status": "running", "stage": "翻译"}
    events.emit_result_snapshot({**base, "last_model_error": "class=quota; http=429"})
    events.emit_result_snapshot({**base, "last_model_error": "class=quota; http=429"})
    events.emit_result_snapshot({**base, "last_model_error": None})
    events.emit_result_snapshot({**base, "last_model_error": "class=quota; http=429"})
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    warnings = [line for line in lines if line["type"] == "warning"]
    assert [w["code"] for w in warnings] == ["model_request_failed", "model_request_failed"]
    assert warnings[0]["message"] == "class=quota; http=429"
