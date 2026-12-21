"""OC-292 / #944 §3: confirmed address/identity constraints in translation prompts."""
from __future__ import annotations

import copy
import json
import uuid

import core
from folith import book_bible_runtime as runtime
from folith.book_bible_runtime import (
    BOOK_BIBLE_CONSTRAINTS_TITLE,
    derive_runtime,
    prompt_glossary_text,
    render_runtime_constraints,
)


def _state_with_turning_point():
    state = core.new_job_state("turning.docx")
    state.update(
        p1_done=True,
        target_lang="简体中文",
        paras=[
            "第七章：周衡对林岚说话。",
            "第八章：周衡对林岚说话。",
        ],
        document_profile={"sections": [
            {"section_id": "ch7", "start_segment": 0, "end_segment": 0,
             "chapter": 7},
            {"section_id": "ch8", "start_segment": 1, "end_segment": 1,
             "chapter": 8},
        ]},
        glossary=core.normalize_glossary([
            {"id": "addr-book", "source": "林岚", "target": "林小姐",
             "preferred": "林小姐", "status": "locked",
             "behavior": "translate", "scope": "book"},
            {"id": "addr-ch7", "source": "林岚", "target": "阿岚",
             "preferred": "阿岚", "status": "locked",
             "behavior": "translate", "scope": "chapter:7"},
        ]),
    )
    return state


def _capture_prompts(tmp_path, monkeypatch, state, glossary=None, *,
                     batch_size=1):
    old_output = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    prompts = []
    try:
        def llm(provider, api_key, model, system, user, temperature=0.1,
                **_kwargs):
            prompts.append((system, user))
            if "专业翻译人员" in system:
                tail = user.split("【待翻译段落（按序号返回等长数组）】", 1)[-1]
                return json.dumps(["译文。" for _ in range(
                    max(1, tail.count("\n") - 1))], ensure_ascii=False)
            return "[]"

        monkeypatch.setattr(core, "call_llm", llm)
        core.translate_stage(
            state, f"runtime-prompt-job-{uuid.uuid4().hex[:10]}",
            glossary if glossary is not None else state.get("glossary") or [],
            "DeepSeek", "key", "model", "简体中文", "",
            enable_review=False, use_tm=False, batch_size=batch_size,
            knowledge_feedback=False, use_translation_cache=False,
            use_knowledge_cache=False)
    finally:
        core.OUTPUT_DIR = old_output
    return [user for system, user in prompts if "专业翻译人员" in system]


def test_turning_point_chapter_seven_and_eight_prompts_differ(tmp_path, monkeypatch):
    state = _state_with_turning_point()
    before_state = copy.deepcopy(state)
    prompts = _capture_prompts(tmp_path, monkeypatch, state)
    assert len(prompts) == 2
    chapter7, chapter8 = prompts
    assert BOOK_BIBLE_CONSTRAINTS_TITLE in chapter7
    assert "使用「阿岚」" in chapter7
    assert "使用「林小姐」" not in chapter7
    assert BOOK_BIBLE_CONSTRAINTS_TITLE in chapter8
    assert "使用「林小姐」" in chapter8
    assert "使用「阿岚」" not in chapter8
    # Prompt-only: the confirmed authorities are not persisted under new keys.
    assert state.get("glossary") == before_state["glossary"]
    assert not any("runtime" in str(key) or "address_rule" in str(key)
                   for key in state)


def test_unconfirmed_candidates_never_enter_runtime_prompt(tmp_path, monkeypatch):
    state = core.new_job_state("candidate.docx")
    state.update(
        p1_done=True,
        target_lang="简体中文",
        paras=["第七章：周衡对林岚说话，He 在场。"],
        document_profile={"sections": [
            {"section_id": "ch7", "start_segment": 0, "end_segment": 0,
             "chapter": 7},
        ]},
        glossary=core.normalize_glossary([
            {"id": "candidate-addr", "source": "林岚", "target": "错误称呼",
             "preferred": "错误称呼", "status": "candidate",
             "behavior": "translate", "scope": "chapter:7"},
            {"id": "provisional-addr", "source": "林岚", "target": "临时称呼",
             "preferred": "临时称呼", "status": "provisional",
             "behavior": "translate", "scope": "chapter:7"},
        ]),
        entity_registry=[{
            "id": "observed-he", "source_form": "He",
            "preferred_target": "祂", "status": "observed",
            "provenance": "generated_continuity", "entity_type": "person",
            "scope": "document", "aliases": [],
        }],
        knowledge_candidates=[{
            "source": "林岚", "observed_target": "未批准候选",
            "status": "emergent_candidate",
        }],
    )
    before = copy.deepcopy(state)
    assert derive_runtime(state).rules == ()
    assert render_runtime_constraints(
        state, state["paras"], segment_ids=[0]) == ""
    assert prompt_glossary_text(
        state, "ORIGINAL", state["paras"], segment_ids=[0]) == "ORIGINAL"
    assert state == before
    prompts = _capture_prompts(tmp_path, monkeypatch, state)
    assert prompts
    for prompt in prompts:
        assert BOOK_BIBLE_CONSTRAINTS_TITLE not in prompt
        assert "错误称呼" not in prompt
        assert "临时称呼" not in prompt
        assert "祂" not in prompt


def test_no_confirmed_entries_keeps_prompt_byte_identical(tmp_path, monkeypatch):
    state = core.new_job_state("plain.docx")
    state.update(
        p1_done=True,
        target_lang="简体中文",
        paras=["第七章：周衡对林岚说话。"],
        document_profile={"sections": [
            {"section_id": "ch7", "start_segment": 0, "end_segment": 0,
             "chapter": 7},
        ]},
    )
    assert derive_runtime(state).entities == ()
    assert render_runtime_constraints(
        state, state["paras"], segment_ids=[0]) == ""
    assert prompt_glossary_text(
        state, "same-glossary", state["paras"], segment_ids=[0]) == "same-glossary"
    baseline_prompts = _capture_prompts(tmp_path, monkeypatch, copy.deepcopy(state))
    old_prompt_glossary_text = runtime.prompt_glossary_text
    monkeypatch.setattr(
        runtime, "prompt_glossary_text",
        lambda _state, glossary_text, *_args, **_kwargs: glossary_text)
    try:
        current_prompts = _capture_prompts(
            tmp_path, monkeypatch, copy.deepcopy(state))
    finally:
        monkeypatch.setattr(runtime, "prompt_glossary_text",
                            old_prompt_glossary_text)
    assert current_prompts == baseline_prompts
    assert all(BOOK_BIBLE_CONSTRAINTS_TITLE not in prompt
               for prompt in current_prompts)


def test_locked_segment_gets_no_runtime_constraint_and_state_is_untouched():
    state = _state_with_turning_point()
    state["pairs"] = [
        {"source": state["paras"][0], "target": "人工锁定译文。",
         "readonly": True, "readonly_reason": "user"},
        {"source": state["paras"][1], "target": ""},
    ]
    before = copy.deepcopy(state)
    mixed = render_runtime_constraints(
        state, state["paras"], segment_ids=[0, 1])
    lines = [line for line in mixed.splitlines() if line.startswith("- 段")]
    assert len(lines) == 1
    assert "段 2" in lines[0] and "使用「林小姐」" in lines[0]
    assert "段 1" not in mixed
    assert render_runtime_constraints(
        state, [state["paras"][0]], segment_ids=[0]) == ""
    assert prompt_glossary_text(
        state, "BASE", [state["paras"][0]], segment_ids=[0]) == "BASE"
    assert state == before


def test_same_segment_two_occurrences_are_judged_separately():
    state = core.new_job_state("two-senses.docx")
    state.update(
        target_lang="简体中文",
        entity_registry=[
            {"id": "poetry-work", "source_form": "Poetry",
             "preferred_target": "《诗歌》", "status": "locked",
             "provenance": "human_locked", "entity_type": "book",
             "scope": "document", "aliases": []},
            {"id": "poetry-concept", "source_form": "poetry",
             "preferred_target": "诗歌", "status": "locked",
             "provenance": "human_locked", "entity_type": "named_concept",
             "scope": "document", "aliases": []},
        ],
    )
    text = "Poetry magazine is poetry."
    constraints = render_runtime_constraints(
        state, [text], segment_ids=[0])
    lines = [line for line in constraints.splitlines() if line.startswith("- 段")]
    assert len(lines) == 2
    assert "原词「Poetry」" in lines[0] and "使用「《诗歌》」" in lines[0]
    assert "原词「poetry」" in lines[1] and "使用「诗歌」" in lines[1]
    assert "《诗歌》" not in lines[1] and "使用「诗歌」" not in lines[0]

    # Occurrence-scoped confirmed entries are also resolved per position.
    scoped = core.new_job_state("occurrence.docx")
    scoped.update(
        target_lang="简体中文",
        glossary=core.normalize_glossary([
            {"id": "occ-0", "source": "林岚", "target": "阿岚",
             "preferred": "阿岚", "status": "locked",
             "behavior": "translate", "scope": "occurrence:0"},
            {"id": "occ-1", "source": "林岚", "target": "林小姐",
             "preferred": "林小姐", "status": "locked",
             "behavior": "translate", "scope": "occurrence:1"},
        ]),
    )
    scoped_text = "林岚看见林岚。"
    scoped_lines = [
        line for line in render_runtime_constraints(
            scoped, [scoped_text], segment_ids=[0]).splitlines()
        if line.startswith("- 段")
    ]
    assert len(scoped_lines) == 2
    assert "使用「阿岚」" in scoped_lines[0]
    assert "使用「林小姐」" in scoped_lines[1]


def test_model_review_mark_is_not_human_confirmation():
    state = {
        "pairs": [],
        "entity_registry": [
            {"source_form": "Alan", "preferred_target": "艾伦", "status": "reviewed"},
            {"source_form": "Bella", "preferred_target": "贝拉", "status": "human_accepted"},
        ],
    }
    rt = derive_runtime(state)
    assert rt.confirmed_count == 1
