"""#857: repair must only touch alerted segments and must not delete examples."""
from __future__ import annotations

import json

import pytest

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
        target_lang="简体中文",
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
        findings=[_ALERT], sources=["source"], target_lang="简体中文",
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


def test_latin_target_normal_edit_is_accepted():
    decision = repair.repair_candidate_guard(
        "The committee approved the plan.",
        "The committee approved the plan.",
        "The committee accepted the plan.",
        finding=_ALERT, target_lang="English")
    assert decision["accepted"] is True
    german = repair.repair_candidate_guard(
        "Der Ausschuss genehmigte den Plan.",
        "Der Ausschuss genehmigte den Plan.",
        "Der Ausschuss akzeptierte den Plan.",
        finding=_ALERT, target_lang="Deutsch")
    assert german["accepted"] is True


def test_ordinary_dialogue_quote_may_be_rephrased():
    english = repair.repair_candidate_guard(
        "He said “I will return.”", "He said “I will return.”",
        "He said he would return.", finding=_ALERT, target_lang="English")
    assert english["accepted"] is True
    chinese = repair.repair_candidate_guard(
        "他说：“我马上回来。”", "他说：“我马上回来。”",
        "他说他马上回来。", finding=_ALERT, target_lang="简体中文")
    assert chinese["accepted"] is True


def test_non_latin_case_example_is_case_sensitive():
    formal = "注意 “Москва” 与 “москва” 的大小写区别。"
    candidate = "注意 “москва” 与 “москва” 的大小写区别。"
    decision = repair.repair_candidate_guard(
        formal, formal, candidate, finding=_ALERT, target_lang="简体中文")
    assert decision["accepted"] is False
    assert decision["reason"] == "quoted_span_removed"


def test_non_latin_target_cannot_be_replaced_by_english():
    candidate = "The committee approved the proposal after a long debate."
    formals = {
        "العربية": "اعتمدت اللجنة الاقتراح بعد نقاش طويل.",
        "Русский": "Комитет одобрил предложение после долгого обсуждения.",
        "한국어": "위원회는 오랜 논의 끝에 그 제안을 승인했다.",
        "日本語": "委員会は長い議論の末にその提案を承認した。",
        "简体中文": "委员会经过长时间讨论后批准了该提案。",
    }
    for lang, formal in formals.items():
        decision = repair.repair_candidate_guard(
            "The committee approved the proposal.",
            formal, candidate, finding=_ALERT, target_lang=lang)
        assert decision["accepted"] is False, lang
        assert decision["reason"] == "target_script_removed", lang


def test_translation_into_each_target_script_is_accepted():
    formal = "The committee approved the proposal."
    candidates = {
        "简体中文": "委员会批准了该提案。",
        "日本語": "委員会はその提案を承認した。",
        "한국어": "위원회는 그 제안을 승인했다.",
        "Deutsch": "Der Ausschuss genehmigte den Vorschlag.",
        "Русский": "Комитет одобрил предложение.",
        "العربية": "وافقت اللجنة على الاقتراح.",
    }
    for lang, candidate in candidates.items():
        decision = repair.repair_candidate_guard(
            formal, formal, candidate, finding=_ALERT, target_lang=lang)
        assert decision["accepted"] is True, (lang, decision)


def test_number_localisation_is_compared_by_value():
    formal = "The committee has 3 proposals."
    for candidate in ("委员会有 3 个提案。", "委员会有三个提案。",
                      "委员会有 3.0 个提案。"):
        decision = repair.repair_candidate_guard(
            formal, formal, candidate, finding=_ALERT, target_lang="简体中文")
        assert decision["accepted"] is True, (candidate, decision)
    wrong = repair.repair_candidate_guard(
        formal, formal, "委员会有 4 个提案。",
        finding=_ALERT, target_lang="简体中文")
    assert wrong["accepted"] is False
    assert wrong["reason"] == "number_removed"


def test_normal_compression_without_entity_loss_is_accepted():
    formal = ("委员会在本次会议上详细讨论了该提案的预算、时间表和实施安排，"
              "并在充分交换意见之后批准了该提案。")
    candidate = "委员会讨论后批准了该提案。"
    decision = repair.repair_candidate_guard(
        "The committee discussed and approved the proposal.",
        formal, candidate, finding=_ALERT, target_lang="简体中文")
    assert decision["accepted"] is True


def test_english_target_core_repair_end_to_end(tmp_path, monkeypatch):
    def fake_llm(provider, key, model, system, user, temperature=0.1, **kwargs):
        if "问题清单" in user:
            return json.dumps(["The committee accepted the proposal."],
                              ensure_ascii=False)
        return json.dumps(["The committee accepted the plan."],
                          ensure_ascii=False)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", fake_llm)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    glossary = [{"source": "proposal", "target": "proposal",
                 "preferred": "proposal", "behavior": "translate",
                 "status": "locked"}]
    state = core.new_job_state("repair-en.docx")
    state["paras"] = ["The committee accepted the proposal."]
    state["target_lang"] = "English"
    core.save_job_state("repair-en", state)
    result = core.translate_stage(
        state, "repair-en", glossary, "DeepSeek", "k", "m", "English", "",
        enable_review=False, use_tm=False, batch_size=1,
        translation_concurrency=1, knowledge_feedback=False,
        use_translation_cache=False)
    assert result["pairs"][0]["target"] == "The committee accepted the proposal."
    overlays = result.get("repair_overlays") or []
    assert overlays
    assert overlays[0]["repair_decisions"][0]["status"] == "accepted"


def test_review_suggestion_overlay_reuses_the_same_guard():
    formal = "她解释说，例句 “a happiness blooms.” 里的 a 表示一种状态。"
    candidate = "她解释说，例句里的 a 表示一种状态。"
    overlay = repair.create_overlay(
        [formal], [candidate], [_ALERT], "review_suggested",
        sources=["She explained the example “a happiness blooms.”"])
    assert overlay["shadow_targets"] == [formal]
    assert overlay["repair_decisions"][0]["reason"] == "quoted_span_removed"


def test_bare_foreign_residue_can_be_translated_when_not_an_example():
    formal = "黄昏时分，iGhetti的飞船降落在港湾附近。"
    candidate = "黄昏时分，伊盖蒂人的飞船降落在港湾附近。"
    decision = repair.repair_candidate_guard(
        "At dusk, the iGhetti ship landed near the harbor.",
        formal, candidate, finding=_ALERT, target_lang="简体中文")
    assert decision["accepted"] is True


def test_latin_target_cannot_be_replaced_by_non_latin_script():
    formal = "The committee approved the plan."
    for lang in ("English", "Deutsch", "Français"):
        for candidate in ("اعتمدت اللجنة الاقتراح.",
                          "委员会批准了该提案。"):
            decision = repair.repair_candidate_guard(
                "The committee approved the proposal.",
                formal, candidate, finding=_ALERT, target_lang=lang)
            assert decision["accepted"] is False, (lang, candidate)
            assert decision["reason"] in {
                "unexpected_target_script", "target_script_removed"}


def test_review_suggestion_guard_rejects_overlay_and_keeps_formal():
    formal = "她解释说，例句 “a happiness blooms.” 里的 a 表示一种状态。"
    suggested = "她解释说，例句里的 a 表示一种状态。"
    overlay = repair.create_overlay(
        [formal], [suggested], [_ALERT], "review_suggested",
        sources=["She explained the example “a happiness blooms.”"])
    evaluated = repair.evaluate_overlay(overlay, [], [])
    assert evaluated["status"] == "rejected"
    assert evaluated["rejection"] == "repair_guard"
    assert repair.promoted_targets(evaluated) == [formal]


def test_review_suggestion_deleting_example_never_reaches_final_target(
    tmp_path, monkeypatch,
):
    source = "She explained the example “a happiness blooms.” in class."
    formal = "她解释说，例句 “a happiness blooms.” 里的 a 表示一种状态。"
    suggested = "她解释说，例句里的 a 表示一种状态。"
    finding = {
        "segment_id": 0, "category": "semantic_accuracy",
        "severity": "actionable", "summary": "例句说明不完整",
        "source_span": None, "target_span": None,
        "explanation": "译文没有完整保留例句。",
        "recommendation": "保留例句并补足说明。",
        "confidence": 0.9, "detector": "Semantic QA",
        "suggested_target": suggested,
    }

    def fake_llm(provider, key, model, system, user, temperature=0.1, **kwargs):
        if "翻译流知识抽取器" in system:
            return "[]"
        if "翻译审校专家" in system or "盲审" in system:
            return json.dumps({"findings": [finding], "evidence_requests": []},
                              ensure_ascii=False)
        return json.dumps([formal], ensure_ascii=False)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", fake_llm)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    state = core.new_job_state("review-suggestion-857.docx")
    state.update(paras=[source], target_lang="简体中文", use_tm=False)
    core.save_job_state("review-suggestion-857", state)
    result = core.translate_stage(
        state, "review-suggestion-857", [], "DeepSeek", "k", "m",
        "简体中文", "", enable_review=True, use_tm=False, batch_size=1,
        translation_concurrency=1, knowledge_feedback=False,
        review_mode="always", use_translation_cache=False)
    assert result["pairs"][0]["target"] == formal
    guarded = [overlay for overlay in result.get("repair_overlays") or []
               if overlay.get("rejection") == "repair_guard"]
    assert guarded and guarded[0]["guard_blocked"] is True
    assert guarded[0]["repair_decisions"][0]["reason"] == "quoted_span_removed"


def test_review_suggestion_overlay_uses_target_language_for_scripts():
    formal = "The committee approved the plan."
    for suggested in ("اعتمدت اللجنة الاقتراح.", "委员会批准了该提案。"):
        overlay = repair.create_overlay(
            [formal], [suggested], [_ALERT], "review_suggested",
            sources=["The committee approved the plan."],
            target_lang="English")
        assert overlay["guard_blocked"] is True
        evaluated = repair.evaluate_overlay(overlay, [], [])
        assert evaluated["status"] == "rejected"
        assert evaluated["rejection"] == "repair_guard"
        assert repair.promoted_targets(evaluated) == [formal]


def test_review_suggestion_overlay_rejects_bare_foreign_example():
    formal = "这里讨论 happiness 这个词的译法。"
    suggested = "这里讨论这个词的译法。"
    overlay = repair.create_overlay(
        [formal], [suggested], [_ALERT], "review_suggested",
        sources=["The word happiness is discussed here."],
        target_lang="简体中文")
    assert overlay["guard_blocked"] is True
    assert overlay["repair_decisions"][0]["reason"] == "foreign_tokens_removed"
    assert repair.evaluate_overlay(overlay, [], [])["status"] == "rejected"


def test_latin_target_allows_a_protected_foreign_quote():
    formal = "The word “مرحبا” means hello."
    candidate = "The term “مرحبا” means hello."
    decision = repair.repair_candidate_guard(
        "The Arabic word “مرحبا” means hello.",
        formal, candidate, finding=_ALERT, target_lang="English")
    assert decision["accepted"] is True


def test_english_review_suggestion_in_arabic_never_reaches_final_target(
    tmp_path, monkeypatch,
):
    formal = "The committee approved the plan."
    suggested = "اعتمدت اللجنة الاقتراح."
    finding = {
        "segment_id": 0, "category": "semantic_accuracy",
        "severity": "actionable", "summary": "语气可以更正式",
        "source_span": None, "target_span": None,
        "explanation": "建议改写。", "recommendation": "采用建议。",
        "confidence": 0.9, "detector": "Semantic QA",
        "suggested_target": suggested,
    }

    def fake_llm(provider, key, model, system, user, temperature=0.1, **kwargs):
        if "翻译流知识抽取器" in system:
            return "[]"
        if "翻译审校专家" in system or "盲审" in system:
            return json.dumps({"findings": [finding], "evidence_requests": []},
                              ensure_ascii=False)
        return json.dumps([formal], ensure_ascii=False)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", fake_llm)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    state = core.new_job_state("review-english-857.docx")
    state.update(paras=["The committee approved the plan."],
                 target_lang="English", use_tm=False)
    core.save_job_state("review-english-857", state)
    result = core.translate_stage(
        state, "review-english-857", [], "DeepSeek", "k", "m", "English", "",
        enable_review=True, use_tm=False, batch_size=1,
        translation_concurrency=1, knowledge_feedback=False,
        review_mode="always", use_translation_cache=False)
    assert result["pairs"][0]["target"] == formal
    guarded = [overlay for overlay in result.get("repair_overlays") or []
               if overlay.get("rejection") == "repair_guard"]
    assert guarded and guarded[0]["guard_blocked"] is True


@pytest.mark.parametrize("case", [
    pytest.param({
        "id": "unalerted_segment",
        "source": "A second sentence.",
        "formal": "第二段初译。",
        "candidate": "第二段被擅自改写。",
        "target_lang": "简体中文",
        "not_alerted": True,
    }, id="01-unalerted-segment"),
    pytest.param({
        "id": "quoted_english_example",
        "source": "She explained the example “a happiness blooms.”",
        "formal": "她解释说，例句 “a happiness blooms.” 里的 a 表示一种状态。",
        "candidate": "她解释说，例句里的 a 表示一种状态。",
        "target_lang": "简体中文",
    }, id="02-quoted-english-example"),
    pytest.param({
        "id": "backtick_case_pair",
        "source": "Note the difference between Internet and internet.",
        "formal": "注意 `Internet` 与 `internet` 的大小写区别。",
        "candidate": "注意大小写区别。",
        "target_lang": "简体中文",
    }, id="03-backtick-case-pair"),
    pytest.param({
        "id": "non_latin_case_pair",
        "source": "Note “Москва” and “москва” differ by case.",
        "formal": "注意 “Москва” 与 “москва” 的大小写区别。",
        "candidate": "注意 “москва” 与 “москва” 的大小写区别。",
        "target_lang": "简体中文",
    }, id="04-non-latin-case-pair"),
    pytest.param({
        "id": "inline_placeholder",
        "source": "Chapter 3 has examples.",
        "formal": "第⟦1⟧章有 3 个例子。",
        "candidate": "第章有 3 个例子。",
        "target_lang": "简体中文",
    }, id="05-inline-placeholder"),
    pytest.param({
        "id": "number",
        "source": "There are 3 examples.",
        "formal": "这里有 3 个例子。",
        "candidate": "这里有个例子。",
        "target_lang": "简体中文",
    }, id="06-number"),
    pytest.param({
        "id": "preserved_url_email",
        "source": "See https://example.com/a or email editor@example.com.",
        "formal": "详见 https://example.com/a 或联系 editor@example.com。",
        "candidate": "详见页面或联系编辑。",
        "target_lang": "简体中文",
    }, id="07-url-email"),
    pytest.param({
        "id": "bare_foreign_word_example",
        "source": "The word happiness is discussed here.",
        "formal": "这里讨论 happiness 这个词的译法。",
        "candidate": "这里讨论这个词的译法。",
        "target_lang": "简体中文",
    }, id="08-bare-foreign-word"),
    pytest.param({
        "id": "hashtag_original",
        "source": "She discussed the influence of the #MeToo movement.",
        "formal": "她谈到了 #MeToo 运动的影响。",
        "candidate": "她谈到了这场运动的影响。",
        "target_lang": "简体中文",
    }, id="09-hashtag-original"),
    pytest.param({
        "id": "work_title_original",
        "source": "She is writing the book Minor Feelings.",
        "formal": "她在写 Minor Feelings 这本书。",
        "candidate": "她在写《少数人的感受》这本书。",
        "target_lang": "简体中文",
    }, id="10-work-title-original"),
    pytest.param({
        "id": "person_name_original",
        "source": "I first met Erin at the high-school art camp.",
        "formal": "我第一次遇见 Erin，是在高中艺术营。",
        "candidate": "我第一次遇见艾琳，是在高中艺术营。",
        "target_lang": "简体中文",
    }, id="11-person-name-original"),
    pytest.param({
        "id": "poem_original_wording",
        "source": "The poem keeps the wording Tyger Tyger.",
        "formal": "诗里保留 Tyger Tyger 的写法。",
        "candidate": "诗里保留老虎老虎的写法。",
        "target_lang": "简体中文",
    }, id="12-poem-original-wording"),
    pytest.param({
        "id": "single_letter_article_example",
        "source": "Here the article a in a happiness blooms. marks a state.",
        "formal": "这里解释 a happiness blooms. 里的 a 表示一种状态。",
        "candidate": "这里解释 a happiness blooms. 里的表示一种状态。",
        "target_lang": "简体中文",
    }, id="13-single-letter-article"),
    pytest.param({
        "id": "delete_only_fragment",
        "source": "It mentions foo here and then continues.",
        "formal": "这里提到 foo，然后继续。",
        "candidate": "这里提到，然后继续。",
        "target_lang": "简体中文",
    }, id="14-delete-only-fragment"),
    pytest.param({
        "id": "wrong_target_script",
        "source": "The committee approved the proposal.",
        "formal": "委员会批准了该提案。",
        "candidate": "The committee approved the proposal.",
        "target_lang": "简体中文",
    }, id="15-wrong-target-script"),
])
def test_fifteen_reported_bad_repair_cases_are_never_auto_adopted(case):
    pairs = _pairs(case["formal"])
    findings = [] if case.get("not_alerted") else [dict(_ALERT, segment_index=0)]
    shadow, decisions = repair.apply_repair_candidates(
        [case["formal"]], [case["candidate"]], [0], pairs,
        findings=findings, sources=[case["source"]],
        target_lang=case["target_lang"],
    )
    assert shadow == [case["formal"]], case["id"]
    assert decisions[0]["status"] != "accepted", case["id"]
    if case.get("not_alerted"):
        assert decisions[0]["reason"] == "not_alerted", case["id"]
    elif decisions[0]["status"] == "needs_review":
        assert decisions[0]["candidate"] == case["candidate"], case["id"]


def test_create_overlay_preserves_source_kind_when_guard_runs():
    formal = "她解释说，例句 “a happiness blooms.” 里的 a 表示一种状态。"
    suggested = "她解释说，例句里的 a 表示一种状态。"
    overlay = repair.create_overlay(
        [formal], [suggested], [_ALERT], "review_suggested",
        sources=["She explained the example “a happiness blooms.”"],
        target_lang="简体中文")
    assert overlay["source"] == "review_suggested"
    assert overlay["guard_blocked"] is True
    assert overlay["shadow_targets"] == [formal]


def test_valid_url_correction_is_accepted_by_guard():
    formal = "详情见 https://example.org/1234 。"
    candidate = "详情见 https://example.org/9999 。"
    decision = repair.repair_candidate_guard(
        "See https://example.org/9999 for details.",
        formal, candidate, finding=_ALERT, target_lang="简体中文")
    assert decision["accepted"] is True


def test_url_deletion_or_invalid_replacement_is_rejected():
    formal = "详情见 https://example.org/1234 。"
    for candidate in ("详情见页面。", "详情见 https:// 。"):
        decision = repair.repair_candidate_guard(
            "See https://example.org/9999 for details.",
            formal, candidate, finding=_ALERT, target_lang="简体中文")
        assert decision["accepted"] is False, candidate
        assert decision["reason"] == "preserved_token_removed", candidate


def test_number_outside_corrected_url_is_still_protected():
    formal = "这里有 3 个链接：https://example.org/1234 。"
    candidate = "这里有 4 个链接：https://example.org/9999 。"
    decision = repair.repair_candidate_guard(
        "There are 3 links: https://example.org/9999 here.",
        formal, candidate, finding=_ALERT, target_lang="简体中文")
    assert decision["accepted"] is False
    assert decision["reason"] == "number_removed"


def test_url_adjacent_chinese_number_deletion_is_rejected():
    formal = "详见https://example.org/1234，共3页。"
    for candidate in (
            "详见https://example.org/9999，共页。",
            "详见https://example.org/1234，共页。"):
        decision = repair.repair_candidate_guard(
            "See https://example.org/9999 here.", formal, candidate,
            finding=_ALERT, target_lang="简体中文")
        assert decision["accepted"] is False, candidate
        assert decision["reason"] == "number_removed", candidate


def test_url_adjacent_parenthesised_number_deletion_is_rejected():
    formal = "详见https://example.org/1234（3页）。"
    decision = repair.repair_candidate_guard(
        "See https://example.org/9999 here.", formal,
        "详见https://example.org/9999（页）。",
        finding=_ALERT, target_lang="简体中文")
    assert decision["accepted"] is False
    assert decision["reason"] == "number_removed"


def test_url_suffix_number_deletion_never_reaches_apply_or_overlay():
    formal = "详见https://example.org/1234，共3页。"
    candidate = "详见https://example.org/9999，共页。"
    shadow, decisions = repair.apply_repair_candidates(
        [formal], [candidate], [0], _pairs(formal),
        findings=[_ALERT], sources=["See https://example.org/9999 here."],
        target_lang="简体中文")
    assert shadow == [formal]
    assert decisions[0]["status"] == "rejected"
    assert decisions[0]["reason"] == "number_removed"

    overlay = repair.create_overlay(
        [formal], [candidate], [_ALERT], "review_suggested",
        sources=["See https://example.org/9999 here."],
        target_lang="简体中文")
    assert overlay["guard_blocked"] is True
    evaluated = repair.evaluate_overlay(overlay, [], [])
    assert evaluated["status"] == "rejected"
    assert repair.promoted_targets(evaluated) == [formal]


def test_url_correction_with_adjacent_chinese_suffix_is_accepted():
    formal = "详见https://example.org/1234，共3页。"
    candidate = "详见https://example.org/9999，共3页。"
    decision = repair.repair_candidate_guard(
        "See https://example.org/9999 here.", formal, candidate,
        finding=_ALERT, target_lang="简体中文")
    assert decision["accepted"] is True


def test_url_token_boundary_stops_at_non_ascii_prose():
    cases = (
        ("简体中文", "详见https://example.org/1234，共3页。",
         "详见https://example.org/9999，共页。"),
        ("한국어", "자세히https://example.org/1234,3페이지.",
         "자세히https://example.org/9999,페이지."),
        ("Русский", "Подробнееhttps://example.org/1234,3стр.",
         "Подробнееhttps://example.org/9999,стр."),
    )
    for lang, formal, candidate in cases:
        decision = repair.repair_candidate_guard(
            "See https://example.org/9999 here.", formal, candidate,
            finding=_ALERT, target_lang=lang)
        assert decision["accepted"] is False, (lang, decision)
        assert decision["reason"] == "number_removed", (lang, decision)


def test_invalid_hostname_urls_are_rejected():
    for bad in ("https://.", "https://..", "https://.com",
                "https://example..org", "https://example.org/1234，共3页。"):
        assert repair._is_valid_url(bad) is False, bad
    assert repair._is_valid_url("https://example.org/1234") is True
    for candidate in ("See https://.", "See https://.."):
        decision = repair.repair_candidate_guard(
            "See https://example.org/9999.", "See https://example.org/1234.",
            candidate, finding=_ALERT, target_lang="English")
        assert decision["accepted"] is False, candidate
