"""#879: parallel understanding requests must inherit the run's reasoning settings.

Document understanding runs its unit digests (and one synopsis-reduce level) on
a ``ThreadPoolExecutor``.  ``core.call_llm`` resolves the reasoning level and
thinking switch from ``core._LLM_CTX``, which is **thread-local**: the pool
thread only inherited the job id, so ``reasoning_effort`` / ``reasoning_modes``
were missing and requests fell back to ``service_default``.

These tests record the actual wire request through the same fake OpenAI SDK the
reasoning tests use, so "the prompt carried the level" is asserted on the body
the endpoint would have received, not on a wrapper's argument.  The last tests
pin the two safe boundaries: an explicit service default still sends nothing,
and two concurrent tasks keep their own level.
"""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

import core
from folith import context
from folith import llm_transport
from folith import usage


class _Completions:
    def __init__(self, owner):
        self.owner = owner

    def create(self, **request):
        with self.owner.lock:
            self.owner.requests.append(request)
        system = request["messages"][0]["content"]
        if "全书理解器" in system:
            content = json.dumps({"summary": "并行概要", "themes": ["theme"]},
                                 ensure_ascii=False)
        else:
            content = json.dumps({
                "summary": "并行单元摘要", "key_entities": [], "key_terms": [],
                "translation_notes": [],
            }, ensure_ascii=False)
        return SimpleNamespace(
            id="r1",
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=None,
        )


class _FakeOpenAI:
    requests: list[dict] = []
    lock = threading.Lock()

    def __init__(self, **kwargs):
        self.chat = SimpleNamespace(completions=_Completions(type(self)))

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _fake_sdk(monkeypatch):
    llm_transport.close_all_clients()
    _FakeOpenAI.requests = []
    monkeypatch.setattr(core, "OpenAI", _FakeOpenAI)
    monkeypatch.setenv("FOLIOTHREAD_LLM_CLIENT_POOL", "1")
    core.set_llm_reasoning_effort(None)
    core.set_llm_reasoning_modes(None, None)
    yield
    core.set_llm_reasoning_effort(None)
    core.set_llm_reasoning_modes(None, None)
    llm_transport.close_all_clients()


def _units(count: int, marker: str) -> list[dict]:
    paragraphs = [f"{marker} paragraph {index}: " + "word " * 30
                  for index in range(count)]
    profile = {"sections": [
        {"section_id": f"s{index}", "start_segment": index,
         "end_segment": index, "topic": f"topic {index}"}
        for index in range(count)]}
    return context.build_semantic_units(paragraphs, profile)


def _long_digests(count: int) -> list[dict]:
    return [{
        "unit_id": f"unit-{index:04d}", "kind": "section", "label": f"unit {index}",
        "start_segment": index, "end_segment": index,
        "summary": f"summary {index} " + ("x" * 700),
        "key_entities": ["entity"], "key_terms": ["term"],
        "open_threads": [], "translation_notes": ["note"], "status": "model",
    } for index in range(count)]


def _request_bodies() -> list[dict]:
    return list(_FakeOpenAI.requests)


def test_parallel_unit_digests_send_the_configured_effort():
    core.set_llm_reasoning_effort("low")
    units = _units(4, "EFFORT")
    context.generate_section_digests(
        units, "OpenAI", "sk-x", "gpt-5", "简体中文",
        call_llm=core.call_llm, max_workers=4)

    bodies = _request_bodies()
    assert len(bodies) >= 4, "all four independent units must hit the endpoint"
    assert {body.get("reasoning_effort") for body in bodies} == {"low"}


def test_parallel_synopsis_reduce_sends_the_configured_effort():
    core.set_llm_reasoning_effort("low")
    context.generate_document_synopsis(
        _long_digests(8), "OpenAI", "sk-x", "gpt-5", "简体中文",
        call_llm=core.call_llm, max_chunk_chars=1000, max_workers=8)

    bodies = _request_bodies()
    assert len(bodies) >= 4, "the first reduce level must fan out"
    assert {body.get("reasoning_effort") for body in bodies} == {"low"}


def test_parallel_digests_honour_auxiliary_thinking_disabled():
    core.set_llm_reasoning_modes(None, "thinking_disabled")
    auxiliary = usage.tracked_call(core.call_llm, usage.empty_usage(),
                                   role="auxiliary")
    units = _units(4, "THINKING")
    context.generate_section_digests(
        units, "OpenCode Go", "sk-x", "deepseek-v4.1-flash", "简体中文",
        call_llm=auxiliary, max_workers=4)

    bodies = _request_bodies()
    assert len(bodies) >= 4
    assert all(body.get("extra_body") == {"thinking": {"type": "disabled"}}
               for body in bodies), [body.get("extra_body") for body in bodies]


def test_explicit_service_default_still_sends_no_reasoning_control():
    core.set_llm_reasoning_effort(None)
    core.set_llm_reasoning_modes(None, None)
    units = _units(4, "DEFAULT")
    context.generate_section_digests(
        units, "OpenAI", "sk-x", "gpt-5", "简体中文",
        call_llm=core.call_llm, max_workers=4)

    bodies = _request_bodies()
    assert len(bodies) >= 4
    assert all("reasoning_effort" not in body and "extra_body" not in body
               for body in bodies)


def test_two_concurrent_tasks_keep_their_own_effort():
    """Two citizens of the same process must not share a thread-local setting."""
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def run(marker: str, effort: str) -> None:
        try:
            core.set_llm_reasoning_effort(effort)
            barrier.wait(timeout=5)
            context.generate_section_digests(
                _units(3, marker), "OpenAI", "sk-x", "gpt-5", "简体中文",
                call_llm=core.call_llm, max_workers=3)
        except BaseException as exc:  # noqa: BLE001 - surfaced after join
            errors.append(exc)

    threads = [threading.Thread(target=run, args=("LOWTASK", "low")),
               threading.Thread(target=run, args=("HIGHTASK", "high"))]
    [thread.start() for thread in threads]
    [thread.join(timeout=15) for thread in threads]
    assert not errors, errors

    by_task: dict[str, set] = {}
    for body in _request_bodies():
        user = body["messages"][1]["content"]
        task = "LOWTASK" if "LOWTASK" in user else (
            "HIGHTASK" if "HIGHTASK" in user else None)
        assert task is not None
        by_task.setdefault(task, set()).add(body.get("reasoning_effort"))
    assert by_task == {"LOWTASK": {"low"}, "HIGHTASK": {"high"}}


def test_trace_level_matches_the_parallel_request_body(tmp_path):
    """Acceptance: the recorded level and the wire body are the same fact."""
    from folith.engine import reasoning_catalog
    from folith.trace import trace

    core.set_llm_reasoning_effort("low")
    run = trace.start_run("t-879", output_dir=tmp_path)
    core._RUNTIME_CTX.job_id = "t-879"
    try:
        context.generate_section_digests(
            _units(4, "TRACE"), "OpenAI", "sk-x", "gpt-5", "简体中文",
            call_llm=core.call_llm, max_workers=4)
    finally:
        del core._RUNTIME_CTX.job_id
        trace.finish_run("t-879")

    bodies = _request_bodies()
    levels = [call["metadata"].get(reasoning_catalog.LEVEL_FIELD)
              for call in run.model_calls]
    assert len(bodies) >= 4 and len(levels) >= 4
    assert {body.get("reasoning_effort") for body in bodies} == {"low"}
    assert {level.get("level") for level in levels} == {"low"}
