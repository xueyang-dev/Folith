"""#878: the task overview must use provider-reported tokens, not a character guess.

``tracked_call`` used to receive only the reply text from ``core.call_llm``; the
``usage`` object went to the request trace only, so the task ledger estimated
every text call from characters even when the provider reported exact tokens.
These tests drive the real ``core.call_llm`` with the fake OpenAI SDK and assert
the ledger, the overview view model, the panel copy, and the cost report agree
for the same requests.  A missing-usage reply stays a clearly labelled estimate.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import core  # noqa: E402
from folith import cost_report, llm_transport, usage  # noqa: E402
from folith.trace import trace  # noqa: E402
from folith.qt import adapter  # noqa: E402


class _Completions:
    def __init__(self, owner):
        self.owner = owner

    def create(self, **request):
        self.owner.requests.append(request)
        return self.owner.response


class _FakeOpenAI:
    requests: list[dict] = []
    response = None

    def __init__(self, **kwargs):
        self.chat = SimpleNamespace(completions=_Completions(type(self)))

    def close(self):
        pass


def _usage(prompt=100, completion=20, total=120, cached=40, reasoning=7):
    return SimpleNamespace(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        prompt_tokens_details=SimpleNamespace(cached_tokens=cached),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning),
    )


def _response(text="译文", usage_value=None):
    return SimpleNamespace(
        id="req-878",
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=usage_value,
    )


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _fake_sdk(tmp_path, monkeypatch):
    llm_transport.close_all_clients()
    _FakeOpenAI.requests = []
    _FakeOpenAI.response = _response(usage_value=_usage())
    monkeypatch.setattr(core, "OpenAI", _FakeOpenAI)
    monkeypatch.setenv("FOLIOTHREAD_LLM_CLIENT_POOL", "1")
    yield
    llm_transport.close_all_clients()


def _tracked(ledger, role="translation"):
    return usage.tracked_call(core.call_llm, ledger, role=role)


def _call(call_fn):
    return call_fn("OpenAI", "sk-x", "gpt-5", "system", "user")


def test_tracked_call_records_provider_tokens_instead_of_estimating():
    ledger = usage.empty_usage()
    assert _call(_tracked(ledger)) == "译文"

    assert ledger["calls"] == 1
    assert ledger["exact_token_calls"] == 1
    assert ledger["prompt_tokens"] == 100
    assert ledger["completion_tokens"] == 20
    assert ledger["total_tokens"] == 120
    assert ledger["cached_tokens"] == 40
    assert ledger["reasoning_tokens"] == 7
    assert ledger["estimated_total_tokens"] == 0


def test_missing_usage_still_gets_a_labelled_estimate():
    _FakeOpenAI.response = _response(usage_value=None)
    ledger = usage.empty_usage()
    _call(_tracked(ledger))

    assert ledger["calls"] == 1
    assert ledger["exact_token_calls"] == 0
    assert ledger["total_tokens"] > 0
    assert ledger["estimated_total_tokens"] == ledger["total_tokens"]


def test_mixed_exact_and_missing_calls_keep_both_kinds():
    ledger = usage.empty_usage()
    _call(_tracked(ledger))
    _FakeOpenAI.response = _response(usage_value=None)
    _call(_tracked(ledger))

    assert ledger["calls"] == 2
    assert ledger["exact_token_calls"] == 1
    assert ledger["estimated_total_tokens"] > 0
    assert ledger["prompt_tokens"] > 100          # exact 100 + estimated part
    assert ledger["cached_token_calls"] == 1      # only the exact call reported it
    assert ledger["reasoning_token_calls"] == 1


def test_overview_prefers_exact_tokens_and_exposes_breakdown():
    state = {"llm_usage": {
        "calls": 2, "failures": 0, "latency_seconds": 1.0,
        "prompt_tokens": 300, "completion_tokens": 60, "total_tokens": 360,
        "cached_tokens": 40, "cached_token_calls": 1,
        "reasoning_tokens": 7, "reasoning_token_calls": 1,
        "exact_token_calls": 1, "estimated_total_tokens": 50,
    }}
    view = adapter.run_facts(state)["usage"]
    assert view["exact"] is False and view["estimated"] is True
    assert view["exact_calls"] == 1 and view["estimated_calls"] == 1
    assert view["estimated_tokens"] == 50
    assert view["cached_tokens"] == 40 and view["cached_available"] is True
    assert view["reasoning_tokens"] == 7 and view["reasoning_available"] is True
    assert view["prompt_tokens"] == 300 and view["completion_tokens"] == 60


def test_overview_and_cost_report_agree_for_the_same_call(tmp_path):
    ledger = usage.empty_usage()
    run = trace.start_run("t-878", output_dir=tmp_path)
    core._RUNTIME_CTX.job_id = "t-878"
    try:
        _call(_tracked(ledger))
    finally:
        del core._RUNTIME_CTX.job_id
        trace.finish_run("t-878")

    paths = list(tmp_path.rglob("requests.jsonl"))
    report = cost_report.build_cost_report(cost_report.read_model_calls(paths))
    assert report["tokens"]["prompt_tokens"]["total"] == ledger["prompt_tokens"] == 100
    assert report["tokens"]["completion_tokens"]["total"] == ledger["completion_tokens"] == 20
    assert report["tokens"]["cached_tokens"]["total"] == ledger["cached_tokens"] == 40
    assert report["tokens"]["reasoning_tokens"]["total"] == ledger["reasoning_tokens"] == 7
    assert report["tokens"]["total_tokens"]["total"] == ledger["total_tokens"] == 120
    assert run.model_calls and run.model_calls[-1]["total_tokens"] == 120


def test_task_details_labels_real_mixed_and_estimated_usage(app):
    from folith.qt import i18n
    from folith.qt.task_details_panel import TaskDetailsPanel

    i18n.set_language("zh-CN")
    panel = TaskDetailsPanel()
    try:
        exact = adapter.run_facts({"llm_usage": {
            "calls": 1, "exact_token_calls": 1, "prompt_tokens": 100,
            "completion_tokens": 20, "total_tokens": 120,
        }})["usage"]
        panel._apply_usage(exact, {})
        text = panel.usage_summary.text()
        assert "输入" in text and "输出" in text
        assert "约" not in text
        assert "提供方的回报" in panel.usage_note.text()

        mixed = adapter.run_facts({"llm_usage": {
            "calls": 2, "exact_token_calls": 1, "prompt_tokens": 200,
            "completion_tokens": 40, "total_tokens": 240,
            "estimated_total_tokens": 50,
        }})["usage"]
        panel._apply_usage(mixed, {})
        text = panel.usage_summary.text()
        assert "1 次为字符估算" in text
        note = panel.usage_note.text()
        assert "混合" in note and "不是账单" in note
    finally:
        panel.deleteLater()


def test_merged_worker_ledger_keeps_cached_and_reasoning_tokens():
    task = usage.empty_usage()
    worker = usage.empty_usage()
    usage.record_call(worker, role="vision", provider="fixture", model="vision-fixture",
                      system_prompt="s", user_prompt="u", completion="ok",
                      usage={"prompt_tokens": 100, "completion_tokens": 20,
                             "total_tokens": 120, "cached_tokens": 40,
                             "reasoning_tokens": 7})
    usage.merge_ledger(task, worker)
    assert task["cached_tokens"] == 40 and task["cached_token_calls"] == 1
    assert task["reasoning_tokens"] == 7 and task["reasoning_token_calls"] == 1
    assert task["exact_token_calls"] == 1
    # The source was reset: a second merge must not double-count.
    usage.merge_ledger(task, worker)
    assert task["reasoning_tokens"] == 7 and task["calls"] == 1
