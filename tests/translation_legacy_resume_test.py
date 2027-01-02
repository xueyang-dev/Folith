"""#644 / CX-52 · 旧任务续跑必须发出与 main 相同的请求。

前两轮的续跑用例直接调用 `core.translate_batch(legacy_policy=True)`，没有经过
`translate_stage` 组装上下文包，所以看不出「最近已接受译文」的段数（本支 3 段、
main 2 段）与修复批的策略。这里走真实入口：

* `translate_stage` 跑一支已在译的任务（有译文、没有 `translation_policy` 标记），
  用模型桩捕获**完整请求**：system prompt、user prompt、温度；
* 同一输入再跑一支新任务，确认它沿用经过对比的提示与温度、记录标记，
  并且采用错位批次重译后的新译文；
* `repair_batch` 的两种策略各跑一次，确认修复批也沿用旧策略。

断言的是 main 的实测值（见 `docs/evidence/0.8.5-644-quality-before-after.md` §5）：
0.8.4 提示原文、温度 0.3、前后各 2 段上下文、最近已接受译文 2 段。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.batch_alignment import numbered_prompt  # noqa: E402

LANG = "简体中文"
PARAS = [f"Sentence number {index} of the synthetic book." for index in range(12)]


def _run_stage(tmp_path, job_id: str, *, state_overrides=None):
    """Run the real `translate_stage` with a recording stub provider."""
    old_output, old_call = core.OUTPUT_DIR, core.call_llm
    core.OUTPUT_DIR = tmp_path
    requests = []

    def llm(provider, api_key, model, system, user, temperature=0.1, **extra):
        if "翻译流知识抽取器" in system:
            return "[]"
        count = max(1, sum(1 for line in numbered_prompt(user).splitlines()
                           if line.strip()[:1].isdigit() and ". " in line))
        requests.append({"system": system, "user": user, "temperature": temperature,
                         "repair": "以下译文未通过检查" in user})
        return json.dumps(["流水线译文。"] * count, ensure_ascii=False)

    core.call_llm = llm
    try:
        state = core.new_job_state(f"{job_id}.txt")
        state["paras"] = list(PARAS)
        state["target_lang"] = LANG
        state.update(state_overrides or {})
        core.translate_stage(
            state, job_id, [], "DeepSeek", "key", "model", LANG, "",
            enable_review=False, use_tm=False)
    finally:
        core.OUTPUT_DIR, core.call_llm = old_output, old_call
    return state, requests


def _legacy_state():
    # 前 6 段已有译文、后 6 段还没有：这正是「已开译的任务续跑」的形状。
    return {"pairs": [{"source": para, "target": f"已有译文 {index}"}
                      for index, para in enumerate(PARAS[:6])]}


def test_a_resumed_legacy_task_sends_the_main_request(tmp_path):
    """4 次请求（2 次翻译 + 2 次修复）逐项等于 main 发出的请求。"""
    _state, requests = _run_stage(tmp_path, "legacy-resume", state_overrides=_legacy_state())
    assert len(requests) == 4, [item["repair"] for item in requests]
    # main 的实测序列：翻译 0.3 / 修复 0.2 / 翻译 0.3 / 修复 0.2。
    assert [item["repair"] for item in requests] == [False, True, False, True]
    assert [round(item["temperature"], 3) for item in requests] == [0.3, 0.2, 0.3, 0.2]
    for item in requests:
        # 0.8.4 原文里的「学术翻译专家」「回忆录」都只在旧提示里出现。
        assert "学术翻译专家" in item["system"]
        assert "回忆录" in item["system"]
    first = requests[0]
    # 最近已接受译文 2 段（本支曾按 3 段组装）。
    assert first["user"].count("[generated]") == 2, first["user"]
    # 后文原文上下文 2 段（本支曾取 4 段）。
    tail = first["user"].split("【后文原文上下文】", 1)[-1].split("【待翻译段落", 1)[0]
    assert tail.count("Sentence number") == 2, tail
    # 修复请求不前置任何上下文（main 没有这一步），user prompt 以检查说明开头。
    for index in (1, 3):
        repair = requests[index]["user"]
        assert "【前文译文参考】" not in repair
        assert "【后文原文】" not in repair
        assert repair.startswith("以下译文未通过检查"), repair[:40]


def test_a_new_task_keeps_the_proven_prompt_and_records_its_policy(tmp_path):
    state, requests = _run_stage(tmp_path, "new-task")
    assert requests
    assert "回忆录" in requests[0]["system"]
    assert round(requests[0]["temperature"], 3) == 0.3
    assert state.get("translation_policy") == "0.9.2.2"


def test_a_task_recorded_on_the_adaptive_prompt_stays_on_it(tmp_path):
    state, requests = _run_stage(
        tmp_path, "adaptive", state_overrides={"translation_policy": "0.8.5"})
    assert requests and "回忆录" not in requests[0]["system"]
    assert state.get("translation_policy") == "0.8.5"


YEARS = [1801, 1823, 1845, 1867, 1889, 1912]


def _run_shifted(tmp_path, monkeypatch, policy=None):
    """The first reply puts every translation one place too early."""
    calls = []

    def llm(provider, api_key, model, system, user, temperature=0.1, **extra):
        if "专业翻译人员" not in system:
            return "[]"
        block = numbered_prompt(user)
        block = block[block.rfind("待翻译段落"):]
        years = [int(y) for y in re.findall(r"opened in (\d{4})", block)]
        calls.append(years)
        out = [f"港口于{year}年开放。" for year in years]
        if len(calls) == 1:
            out = out[1:] + ["港口至今仍在使用。"]
        return json.dumps(out, ensure_ascii=False)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", llm)
    state = core.new_job_state("shift.txt")
    state["paras"] = [f"The harbour opened in {year}." for year in YEARS]
    state["target_lang"] = LANG
    if policy:
        state["translation_policy"] = policy
    core.translate_stage(state, "shift", [], "DeepSeek", "key", "model", LANG, "",
                         enable_review=False, use_tm=False)
    return [pair["target"] for pair in state["pairs"]], calls


def test_a_new_task_uses_the_new_translation_of_a_shifted_batch(tmp_path, monkeypatch):
    targets, calls = _run_shifted(tmp_path, monkeypatch)
    assert targets == [f"港口于{year}年开放。" for year in YEARS]
    assert calls[0] == calls[1] and len(calls[0]) > 2  # the whole batch, asked again


def _capture_repair(legacy: bool):
    seen = {}

    def fake(provider, api_key, model, system, user, temperature=0.1, **extra):
        seen.update({"system": system, "user": user, "temperature": temperature})
        return json.dumps(["修正后译文。"], ensure_ascii=False)

    core.repair_batch(
        ["He said, “No.”"], ["他说，没有。"],
        [{"segment_index": 0, "severity": "actionable", "reason": "引号缺失"}],
        "", "", LANG, "DeepSeek", "key", "model",
        call_llm_fn=fake,
        context_packet={"current_batch": ["He said, “No.”"],
                        "previous_source_context": ["Previous source line."],
                        "next_source_context": ["Next source line."]},
        ctx_prev=["Previous source line."], ctx_next=["Next source line."],
        legacy_policy=legacy)
    return seen


def test_the_repair_batch_follows_the_task_policy():
    legacy = _capture_repair(True)
    modern = _capture_repair(False)
    assert "回忆录" in legacy["system"]
    assert "回忆录" not in modern["system"]
    # 旧任务：与 main 相同，不前置上下文；新任务：带上邻句上下文。
    assert "【前文译文参考】" not in legacy["user"]
    assert "【后文原文】" not in legacy["user"]
    assert "Previous source line." not in legacy["user"]
    assert "Next source line." in modern["user"]


def test_a_new_task_from_a_file_is_not_an_old_task(tmp_path, monkeypatch):
    """Through the whole pipeline: reading the source sets ``p1_done`` before
    translation starts, and that alone must not count as an old task."""
    systems = []

    def llm(provider, api_key, model, system, user, temperature=0.1, **extra):
        count = sum(1 for line in numbered_prompt(user).splitlines()
                    if line.strip()[:1].isdigit() and ". " in line)
        if "专业翻译人员" not in system:
            return "{}"
        systems.append(system)
        return json.dumps(["流水线译文。"] * max(1, count), ensure_ascii=False)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", llm)
    data = "\n\n".join(PARAS).encode("utf-8")
    job_id = core.file_job_id(data)
    core.run_job_pipeline(
        job_id, "book.txt", data, provider="DeepSeek", api_key="key", model="model",
        target_lang=LANG, auto_term=False, enable_report=False, translation_theory="",
        enable_review=False, enable_annotate=False, enable_understanding=False,
        use_tm=False)
    state = core.load_job_state(job_id)
    assert state["p1_done"] and systems
    assert all("回忆录" in system for system in systems)
    assert state.get("translation_policy") == "0.9.2.2"
