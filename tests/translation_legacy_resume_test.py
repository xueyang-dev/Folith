"""#644 / CX-52 · 旧任务续跑必须发出与 main 相同的请求。

前两轮的续跑用例直接调用 `core.translate_batch(legacy_policy=True)`，没有经过
`translate_stage` 组装上下文包，所以看不出「最近已接受译文」的段数（本支 3 段、
main 2 段）与修复批的策略。这里走真实入口：

* `translate_stage` 跑一支已在译的任务（有译文、没有 `translation_policy` 标记），
  用模型桩捕获**完整请求**：system prompt、user prompt、温度；
* 同一输入再跑一支新任务，确认它用新策略并记录标记；
* `repair_batch` 的两种策略各跑一次，确认修复批也沿用旧策略。

断言的是 main 的实测值（见 `docs/evidence/0.8.5-644-quality-before-after.md` §5）：
0.8.4 提示原文、温度 0.3、前后各 2 段上下文、最近已接受译文 2 段。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402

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
        count = max(1, sum(1 for line in user.splitlines()
                           if line.strip()[:1].isdigit() and ". " in line))
        requests.append({"system": system, "user": user, "temperature": temperature})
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
    _state, requests = _run_stage(tmp_path, "legacy-resume", state_overrides=_legacy_state())
    assert requests, "stage 没有发出请求"
    first = requests[0]
    # 0.8.4 的提示原文与温度：与 main 上发出的请求一致。
    # 0.8.4 原文里的「学术翻译专家」「回忆录」都是旧提示独有的措辞。
    assert "学术翻译专家" in first["system"]
    assert "回忆录" in first["system"]
    assert first["temperature"] == pytest.approx(0.3)
    # 最近已接受译文 2 段（本支曾按 3 段组装）。
    assert first["user"].count("[generated]") == 2, first["user"]
    # 后文原文上下文 2 段（本支曾取 4 段）。
    tail = first["user"].split("【后文原文上下文】", 1)[-1]
    tail = tail.split("【待翻译段落", 1)[0]
    assert tail.count("Sentence number") == 2, tail


def test_a_new_task_uses_the_new_policy_and_records_it(tmp_path):
    state, requests = _run_stage(tmp_path, "new-task")
    assert requests
    assert "专业翻译人员" in requests[0]["system"]
    assert "回忆录" not in requests[0]["system"]
    assert state.get("translation_policy") == "0.8.5"


def _capture_repair(legacy: bool):
    seen = {}

    def fake(provider, api_key, model, system, user, temperature=0.1, **extra):
        seen.update({"system": system, "user": user, "temperature": temperature})
        return json.dumps(["修正后译文。"], ensure_ascii=False)

    core.repair_batch(
        ["He said, “No.”"], ["他说，没有。"],
        [{"segment_index": 0, "severity": "actionable", "reason": "引号缺失"}],
        "", "", LANG, "DeepSeek", "key", "model",
        call_llm_fn=fake, legacy_policy=legacy)
    return seen


def test_the_repair_batch_follows_the_task_policy():
    legacy = _capture_repair(True)
    modern = _capture_repair(False)
    assert "回忆录" in legacy["system"]
    assert "回忆录" not in modern["system"]
