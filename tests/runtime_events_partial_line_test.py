"""Reading JSONL logs while another writer is still appending a line."""
from __future__ import annotations

import json

import pytest

import core
from folith import checkpoint, cost_report


@pytest.mark.parametrize("limit", [None, 5])
def test_half_written_last_line_is_skipped(tmp_path, monkeypatch, limit):
    path = tmp_path / "runtime_events.jsonl"
    monkeypatch.setattr(core, "runtime_events_path", lambda _job_id: path)
    whole = [json.dumps({"event": "step", "message": f"正在翻译 {n}"},
                        ensure_ascii=False).encode("utf-8") for n in range(2)]
    last = json.dumps({"event": "step", "message": "正在复审"},
                      ensure_ascii=False).encode("utf-8")
    prefix = b"\n".join(whole) + b"\n"
    # Every cut point, including the ones inside a multi-byte character.
    for cut in range(len(last)):
        path.write_bytes(prefix + last[:cut])
        messages = [event["message"] for event in core.read_runtime_events("job", limit)]
        assert messages == ["正在翻译 0", "正在翻译 1"], cut
    path.write_bytes(prefix + last + b"\n")
    assert [event["message"] for event in core.read_runtime_events("job", limit)] == [
        "正在翻译 0", "正在翻译 1", "正在复审"]


def _half_lines(path, make, count):
    lines = [json.dumps(make(n), ensure_ascii=False).encode("utf-8") for n in range(count + 1)]
    for cut in range(len(lines[-1])):
        path.write_bytes(b"\n".join(lines[:-1]) + b"\n" + lines[-1][:cut])
        yield cut


def test_model_call_report_skips_a_half_written_line(tmp_path):
    path = tmp_path / "requests.jsonl"
    for cut in _half_lines(path, lambda n: {"event": "model_call", "model": f"模型 {n}"}, 2):
        assert [c["model"] for c in cost_report.read_model_calls([path])] == ["模型 0", "模型 1"], cut


def test_checkpoint_events_skip_a_half_written_line(tmp_path):
    path = checkpoint.events_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for cut in _half_lines(path, lambda n: {"event": "saved", "note": f"第 {n} 批"}, 2):
        assert [e["note"] for e in checkpoint.read_events(tmp_path)] == ["第 0 批", "第 1 批"], cut
