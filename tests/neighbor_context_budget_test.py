"""#649 (D-6) · the neighbour window is budgeted, and repair sees its context.

Two halves, and both are checked here because the ticket asks for evidence per
half:

1. **Neighbour window.**  Two segments are the floor.  Under sentence
   segmentation or dialogue prose a ±2 window can be a few words ("No." /
   "Wait."), which drops the speaker, the referent and the scene tone from the
   prompt, so short lines widen up to 6 preceding / 4 following segments until
   the character budget (700 / 350) is reached.  Long paragraphs reach the budget
   with one or two and stop at the floor, so the prompt stays bounded.  Blocked
   source segments are skipped and do not consume the window.  A task still on
   the 0.8.4 policy keeps the historic ±2 (CX-49 / CX-54), and
   ``recent_target_context`` is 3 segments for new tasks.

2. **Context-aware repair.**  ``repair_batch`` receives the context packet, so an
   automatic repair of a deterministic finding is written with the surrounding
   source/target and the entity continuity hints instead of in isolation.
   (Implemented by #644; the tests here pin the contract the ticket asks for.)
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import core
from folith import context as _context
from folith import persistence_profiler
from folith.engine import quality_tuning as qt
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal

TARGET_LANG = "简体中文"


@pytest.fixture
def job_env(tmp_path: Path, monkeypatch):
    old_out = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    repo.invalidate_cache()
    journal.reset_dir_cache()
    persistence_profiler.disable()
    persistence_profiler.reset()
    core.reset_tm_dir_cache()
    try:
        yield tmp_path
    finally:
        core.OUTPUT_DIR = old_out
        repo.invalidate_cache()
        journal.reset_dir_cache()
        persistence_profiler.disable()
        persistence_profiler.reset()
        core.reset_tm_dir_cache()


# ---------------------------------------------------------------------------
# 1 · the window
# ---------------------------------------------------------------------------
def test_short_lines_widen_up_to_the_cap():
    paras = [f"Line {index}." for index in range(20)]
    prev = qt.select_neighbor_source_context(
        paras, 10, 11, direction="prev", target_chars=700)
    assert len(prev) == qt.PREV_CONTEXT_MAX_ITEMS == 6
    assert prev == [f"Line {index}." for index in range(4, 10)]
    nxt = qt.select_neighbor_source_context(
        paras, 10, 12, direction="next", target_chars=350)
    assert len(nxt) == qt.NEXT_CONTEXT_MAX_ITEMS == 4
    assert nxt == [f"Line {index}." for index in range(12, 16)]


def test_long_paragraphs_stop_at_the_floor():
    paras = [f"P{index}-" + "x" * 600 for index in range(12)]
    prev = qt.select_neighbor_source_context(paras, 8, 9, direction="prev")
    assert len(prev) == qt.PREV_CONTEXT_MIN_ITEMS == 2
    nxt = qt.select_neighbor_source_context(paras, 8, 9, direction="next")
    assert len(nxt) == qt.NEXT_CONTEXT_MIN_ITEMS == 2


def test_the_character_budget_is_what_stops_the_expansion():
    """Two short lines are not enough, but one long line reaches the budget."""
    paras = ["short"] * 8 + ["L" * 800, "short", "Target"]
    prev = qt.select_neighbor_source_context(paras, 10, 11, direction="prev")
    assert len(prev) == 2, "长段落一进来就够预算，扩到最小段数即止"
    assert prev == ["L" * 800, "short"], "窗口必须按文档顺序返回"


def test_blocked_source_segments_are_skipped_and_do_not_consume_the_window():
    paras = [f"Line {index}." for index in range(12)]
    prev = qt.select_neighbor_source_context(
        paras, 10, 11, direction="prev", blocked={9, 8, 7})
    assert prev == [f"Line {index}." for index in (1, 2, 3, 4, 5, 6)]
    assert not any("Line 7." == item or "Line 8." == item or "Line 9." == item
                   for item in prev)


def test_the_window_stops_at_the_document_edges():
    # ``start_index``/``end_index`` are the batch bounds: "next" begins at
    # ``end_index``, so a two-segment batch [0, 2) looks forward from index 1.
    paras = ["a", "b", "Target"]
    assert qt.select_neighbor_source_context(paras, 0, 2, direction="prev") == []
    assert qt.select_neighbor_source_context(paras, 0, 2, direction="next") == ["Target"]
    assert qt.select_neighbor_source_context(paras, 2, 3, direction="next") == []
    assert qt.select_neighbor_source_context(paras, 3, 3, direction="next") == []


def test_the_legacy_override_reproduces_the_historic_two_each_side():
    paras = [f"Line {index}." for index in range(20)]
    prev = qt.select_neighbor_source_context(
        paras, 10, 11, direction="prev", max_items=2)
    assert prev == ["Line 8.", "Line 9."]
    nxt = qt.select_neighbor_source_context(
        paras, 10, 12, direction="next", max_items=2)
    assert nxt == ["Line 12.", "Line 13."]


def test_recent_target_context_is_three_segments_for_new_tasks():
    assert qt.RECENT_TARGET_CONTEXT_COUNT == 3
    pairs = [{"source": f"s{index}", "target": f"t{index}", "reviewed": True}
             for index in range(6)]
    selected = _context.recent_target_context(pairs, 6, qt.RECENT_TARGET_CONTEXT_COUNT)
    assert [item["segment_index"] for item in selected] == [3, 4, 5]


# ---------------------------------------------------------------------------
# 2 · the prompt the translator actually receives
# ---------------------------------------------------------------------------
SHORT_LINES = [
    "No.",
    "Wait.",
    "Who is she?",
    "She ran.",
    "He stayed.",
    "The keeper turns the page.",
    "Nobody speaks in the archive.",
    "The lamp flickers once.",
    "Snow falls on the square.",
    "The door closes.",
    "A new sentence begins here.",
    "The archive is quiet again.",
]


def _run(job_id: str, monkeypatch, *, paragraphs, legacy: bool):
    state = core.new_job_state("neighbors.docx")
    state["paras"] = list(paragraphs)
    state["project_id"] = f"proj-{job_id}"
    state["review_mode"] = "always"
    state["translation_policy"] = "0.8.4" if legacy else "0.8.5"
    core.save_job_state(job_id, state)
    prompts = []

    def fake_llm(_provider, _api_key, _model, system_prompt, user_prompt, **_kwargs):
        if "独立的翻译审校专家" in (system_prompt or ""):
            return json.dumps({"findings": [], "evidence_requests": []},
                              ensure_ascii=False)
        prompts.append(user_prompt)
        import re
        marker = "待翻译段落"
        section = user_prompt[user_prompt.rfind(marker):] if marker in user_prompt else user_prompt
        tagged = re.findall(r"^【(?:条目|待译条目|待译项|ITEM-TAG)\s*\d+】\n([^\n]*)",
                            section, re.MULTILINE)
        translated = [f"译文：{item}" for item in tagged]
        if not translated:
            for line in user_prompt.splitlines():
                stripped = line.strip()
                if stripped and stripped[0].isdigit() and ". " in stripped:
                    translated.append(f"译文：{stripped.split('. ', 1)[1]}")
        return json.dumps(translated, ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    core.reset_tm_dir_cache()
    core.translate_stage(
        state, job_id, glossary=[], provider="DeepSeek", api_key="k", model="m",
        target_lang=TARGET_LANG, style_rules="", enable_review=False, use_tm=False,
        batch_size=2, translation_concurrency=1)
    return prompts


def test_a_new_task_prompt_carries_the_widened_window(job_env: Path, monkeypatch):
    prompts = _run("neighbors-new", monkeypatch, paragraphs=SHORT_LINES, legacy=False)
    assert prompts
    # The batch that starts at segment 6 sees five short preceding lines in the
    # new-task window; ±2 would only have carried "She ran." / "He stayed.".
    joined = "\n".join(prompts)
    assert "- Wait." in joined and "- Who is she?" in joined
    assert "- No." in joined


def test_a_legacy_task_prompt_keeps_the_narrow_window(job_env: Path, monkeypatch):
    prompts = _run("neighbors-legacy", monkeypatch, paragraphs=SHORT_LINES, legacy=True)
    assert prompts
    joined = "\n".join(prompts)
    assert "- She ran." in joined and "- He stayed." in joined
    assert "- No." not in joined, "旧任务的下一批必须渲染与之前相同的提示（CX-49）"


# ---------------------------------------------------------------------------
# 2 · context-aware repair
# ---------------------------------------------------------------------------
def test_repair_batch_prompt_carries_previous_target_following_source_and_entities():
    captured = {}

    def fake_llm(_provider, _api_key, _model, _system, user_prompt, **_kwargs):
        captured["user"] = user_prompt
        return json.dumps(["修好的译文"], ensure_ascii=False)

    packet = {
        "previous_source_context": ["She opened the door.", "Nora waited."],
        "previous_accepted_target_context": [
            {"source": "She opened the door.", "target": "她推开了门。"},
            {"source": "Nora waited.", "target": "诺拉等着。"},
        ],
        "next_source_context": ["He smiled at Nora."],
        "entity_hints": [{"source_form": "Nora", "preferred_target": "诺拉"}],
    }
    out = core.repair_batch(
        ["Hello Nora."], ["Hello 诺拉。"],
        [{"segment_index": 0, "severity": "actionable", "reason": "残留英文"}],
        "", "", TARGET_LANG, "OpenAI", "k", "m",
        call_llm_fn=fake_llm, context_packet=packet)
    assert out == ["修好的译文"]
    prompt = captured["user"]
    assert "她推开了门。" in prompt, "前文译文参考缺失"
    assert "Nora waited." in prompt, "前文原文缺失"
    assert "He smiled at Nora." in prompt, "后文原文缺失"
    assert "Nora -> 诺拉" in prompt, "专名连续性提示缺失"


def test_repair_batch_stays_context_free_for_a_legacy_task():
    """CX-54: a legacy task's repair request must not gain the prefix."""
    captured = {}

    def fake_llm(_provider, _api_key, _model, _system, user_prompt, **_kwargs):
        captured["user"] = user_prompt
        return json.dumps(["修好的译文"], ensure_ascii=False)

    packet = {"previous_source_context": ["She opened the door."],
              "next_source_context": ["He smiled."],
              "entity_hints": [{"source_form": "Nora", "preferred_target": "诺拉"}]}
    core.repair_batch(
        ["Hello Nora."], ["Hello 诺拉。"],
        [{"segment_index": 0, "severity": "actionable", "reason": "残留英文"}],
        "", "", TARGET_LANG, "OpenAI", "k", "m",
        call_llm_fn=fake_llm, context_packet=packet, legacy_policy=True)
    assert "她推开了门。" not in captured["user"]
    assert "He smiled." not in captured["user"]
    assert "Nora -> 诺拉" not in captured["user"]


def test_repair_batch_without_a_packet_has_no_context_prefix():
    captured = {}

    def fake_llm(_provider, _api_key, _model, _system, user_prompt, **_kwargs):
        captured["user"] = user_prompt
        return json.dumps(["修好的译文"], ensure_ascii=False)

    core.repair_batch(
        ["Hello Nora."], ["Hello 诺拉。"],
        [{"segment_index": 0, "severity": "actionable", "reason": "残留英文"}],
        "", "", TARGET_LANG, "OpenAI", "k", "m", call_llm_fn=fake_llm)
    assert captured["user"].startswith("以下译文未通过检查")
