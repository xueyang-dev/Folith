"""#857: repair must only touch alerted segments and must not delete examples."""
from __future__ import annotations

import json

import core
from folith import repair

_ALERT = {"segment_index": 0, "severity": "actionable",
          "type": "source_language_residue", "reason": "source-language residue"}


def _pairs(*targets: str):
    return [{"source": f"source {index}", "target": target}
            for index, target in enumerate(targets)]


def test_candidate_for_unalerted_segment_is_ignored():
    pairs = _pairs("初译零", "初译一")
    shadow, decisions = repair.apply_repair_candidates(
        ["初译零", "初译一"],
        ["模型改零", "模型擅自改一"],
        [0, 1],
        pairs,
        findings=[dict(_ALERT, segment_index=1)],
        sources=["source 0", "source 1"],
    )
    assert shadow == ["初译零", "模型擅自改一"]
    assert decisions[0]["status"] == "rejected"
    assert decisions[0]["reason"] == "not_alerted"
    assert decisions[1]["status"] == "accepted"


def test_alerted_candidate_that_deletes_quoted_example_is_rejected():
    formal = "她解释说，例句 “a happiness blooms.” 里的 a 表示一种状态。"
    candidate = "她解释说，例句里的 a 表示一种状态。"
    decision = repair.repair_candidate_guard(
        "She explained the example “a happiness blooms.”",
        formal,
        candidate,
        finding=_ALERT,
    )
    assert decision["accepted"] is False
    assert decision["reason"] == "quoted_span_removed"


def test_case_and_spelling_examples_in_backticks_are_kept():
    formal = "注意 `Internet` 与 `internet` 的大小写区别。"
    candidate = "注意大小写区别。"
    decision = repair.repair_candidate_guard(
        "Note the difference between Internet and internet.",
        formal,
        candidate,
        finding=_ALERT,
    )
    assert decision["accepted"] is False
    assert decision["reason"] == "quoted_span_removed"


def test_inline_placeholders_and_numbers_are_protected():
    formal = "第⟦1⟧章有 3 个例子。"
    candidate = "第章有个例子。"
    decision = repair.repair_candidate_guard(
        "Chapter 3 has examples.", formal, candidate, finding=_ALERT)
    assert decision["accepted"] is False
    assert decision["reason"] in {"inline_placeholder_removed", "number_removed"}

    number = repair.repair_candidate_guard(
        "There are 3 examples.", "这里有 3 个例子。", "这里有个例子。",
        finding=_ALERT)
    assert number["accepted"] is False
    assert number["reason"] == "number_removed"


def test_ambiguous_bare_foreign_word_removal_becomes_needs_review():
    formal = "这里讨论 happiness 这个词的译法。"
    candidate = "这里讨论这个词的译法。"
    decision = repair.repair_candidate_guard(
        "The word happiness is discussed here.",
        formal,
        candidate,
        finding=_ALERT,
    )
    assert decision["accepted"] is False
    assert decision["status"] == "needs_review"
    assert decision["reason"] == "foreign_tokens_removed"
    assert "happiness" in decision["signals"]["missing_tokens"]


def test_fully_untranslated_segment_can_be_replaced():
    formal = "This is an untranslated English sentence that should be translated."
    candidate = "这是一句应该翻译的英文句子。"
    decision = repair.repair_candidate_guard(
        formal, formal, candidate, finding=_ALERT, target_lang="简体中文")
    assert decision["accepted"] is True


def test_normal_alerted_repair_is_applied_and_preserves_formal_others():
    pairs = _pairs("初译零", "初译一")
    findings = [dict(_ALERT, segment_index=0)]
    shadow, decisions = repair.apply_repair_candidates(
        ["初译零", "初译一"],
        ["修好的零", "模型擅自改一"],
        [0, 1],
        pairs,
        findings=findings,
        sources=["source 0", "source 1"],
    )
    assert shadow == ["修好的零", "初译一"]
    assert decisions[0]["status"] == "accepted"
    assert decisions[1]["reason"] == "not_alerted"


def test_incomplete_translation_callback_rejects_candidate():
    formal = "旧译完整。"
    candidate = "旧译。"
    decision = repair.repair_candidate_guard(
        "source", formal, candidate, finding=_ALERT,
        is_incomplete=lambda source, target: target == "旧译。",
    )
    assert decision["accepted"] is False
    assert decision["reason"] == "incomplete_translation"


def test_guard_keeps_candidate_for_pending_review():
    formal = "这里讨论 happiness 这个词的译法。"
    candidate = "这里讨论这个词的译法。"
    pairs = _pairs(formal)
    shadow, decisions = repair.apply_repair_candidates(
        [formal], [candidate], [0], pairs,
        findings=[_ALERT], sources=["source"],
    )
    assert shadow == [formal]
    assert decisions[0]["status"] == "needs_review"
    assert decisions[0]["candidate"] == candidate


def test_core_repair_keeps_example_and_unalerted_segment(tmp_path, monkeypatch):
    """End-to-end: a batch repair response cannot touch the whole batch."""
    def fake_llm(provider, key, model, system, user, temperature=0.1, **kwargs):
        if "问题清单" in user:
            return json.dumps(
                ["她写了 这句话说明冠词。", "第二段被擅自改写。"], ensure_ascii=False)
        return json.dumps(
            ["她写了 a happiness blooms. 这句话说明冠词。", "第二段初译。"],
            ensure_ascii=False)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", fake_llm)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    state = core.new_job_state("repair-857.docx")
    state["paras"] = ["She wrote a happiness blooms.", "A second sentence."]
    state["target_lang"] = "简体中文"
    core.save_job_state("repair-857", state)
    result = core.translate_stage(
        state, "repair-857", [], "DeepSeek", "k", "m", "简体中文", "",
        enable_review=False, use_tm=False, batch_size=2,
        translation_concurrency=1, knowledge_feedback=False,
        use_translation_cache=False)

    assert [pair["target"] for pair in result["pairs"]] == [
        "她写了 a happiness blooms. 这句话说明冠词。",
        "第二段初译。",
    ]
    overlays = result.get("repair_overlays") or []
    assert overlays, "the repair overlay should be recorded even when rejected"
    decisions = overlays[0]["repair_decisions"]
    assert decisions[0]["status"] == "needs_review"
    assert decisions[0]["reason"] == "foreign_tokens_removed"
    assert decisions[0]["candidate"] == "她写了 这句话说明冠词。"
    assert decisions[1]["status"] == "rejected"
    assert decisions[1]["reason"] == "not_alerted"
