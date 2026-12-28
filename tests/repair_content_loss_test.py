"""#857: automatic repair only touches alerted segments and never drops protected content."""
from __future__ import annotations

import json

import core
from folith import delivery, models, repair


def _run_translate(tmp_path, monkeypatch, *, job_id, sources, translations,
                   repairs, batch_size=None, glossary=(), target_lang="简体中文"):
    def fake_llm(provider, key, model, system, user, temperature=0.1, **kwargs):
        if "问题清单" in user:
            return json.dumps(repairs, ensure_ascii=False)
        import re
        marker = "待翻译段落"
        section = user[user.rfind(marker):] if marker in user else user
        tagged = re.findall(r"^【(?:条目|待译条目|待译项|ITEM-TAG)\s*\d+】\n([^\n]*)",
                            section, re.MULTILINE)
        if tagged and len(tagged) < len(sources):
            picked = [
                translations[sources.index(item)] if item in sources else translations[0]
                for item in tagged
            ]
            return json.dumps(picked, ensure_ascii=False)
        return json.dumps(translations, ensure_ascii=False)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", fake_llm)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    state = core.new_job_state(f"{job_id}.docx")
    state["paras"] = list(sources)
    state["target_lang"] = target_lang
    core.save_job_state(job_id, state)
    return core.translate_stage(
        state, job_id, list(glossary), "DeepSeek", "k", "m", target_lang, "",
        enable_review=False, use_tm=False, batch_size=batch_size or len(sources),
        translation_concurrency=1, knowledge_feedback=False,
        use_translation_cache=False)


def _glossary_entry(source, target):
    entry = models.normalize_glossary_entry({
        "source": source, "target": target, "preferred": target,
        "behavior": "translate", "status": "locked", "scope": "document"})
    assert entry is not None
    return entry


def test_857_minimal_repair_keeps_example_and_warning(tmp_path, monkeypatch):
    source = "She wrote “a happiness blooms.”"
    formal = "她写了 a happiness blooms. 这句话说明冠词。"
    candidate = "她写了 这句话说明冠词。"
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-857-min",
        sources=[source], translations=[formal], repairs=[candidate])
    assert result["pairs"][0]["target"] == formal
    findings = [f for f in result["findings"]
                if f.get("segment_index") == 0
                and f.get("category") == "source_language_residue"
                and not f.get("resolved")]
    assert findings, result["findings"]
    overlay = result["repair_overlays"][0]
    assert overlay["status"] == "needs_review"
    assert overlay["reason"] == "content_loss"
    decision = overlay["repair_decisions"][0]
    assert decision["status"] == "needs_review"
    assert decision["reason"] == "content_loss"
    assert decision["candidate"] == candidate
    assert overlay["shadow_targets"] == [candidate]


def test_unalerted_segment_is_never_rewritten(tmp_path, monkeypatch):
    formal0 = "她写了 a happiness blooms. 这句话说明冠词。"
    formal1 = "第二段初译。"
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-857-unalerted",
        sources=["She wrote “a happiness blooms.”", "A second sentence."],
        translations=[formal0, formal1],
        repairs=["她写了 这句话说明冠词。", "第二段被擅自改写。"],
        batch_size=2)
    assert [pair["target"] for pair in result["pairs"]] == [formal0, formal1]
    overlay = result["repair_overlays"][0]
    assert overlay["status"] == "needs_review"
    assert overlay["repair_decisions"][1]["reason"] == "not_alerted"
    assert any(f.get("segment_index") == 0
               and f.get("category") == "source_language_residue"
               for f in result["findings"])


def test_fully_untranslated_segment_is_repaired(tmp_path, monkeypatch):
    source = ("The ancient library kept every letter and every record of the town "
              "for more than three hundred years, and archivists still read them.")
    formal = "图书馆保存旧信。"
    candidate = "这座古老图书馆保存了镇上每一封信和记录三百多年，档案员至今仍在阅读。"
    assert core.is_incomplete_translation(source, formal)
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-857-untranslated",
        sources=[source], translations=[formal], repairs=[candidate])
    assert result["pairs"][0]["target"] == candidate


def test_digit_loss_is_blocked_but_wording_change_is_adopted(tmp_path, monkeypatch):
    source = "There are 3 examples and 5 notes."
    formal = "共有 3 个 happiness，以及若干条笔记。"
    bad = "共有 happiness，以及若干条笔记。"
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-857-digit-loss",
        sources=[source], translations=[formal], repairs=[bad])
    assert result["pairs"][0]["target"] == formal
    overlay = result["repair_overlays"][0]
    assert overlay["status"] == "needs_review"
    assert overlay["repair_decisions"][0]["reason"] == "content_loss"
    assert any(f.get("category") == "numeric_integrity"
               and not f.get("resolved") for f in result["findings"])

    good = "共有 3 个 happiness，以及 5 条笔记。"
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-857-wording",
        sources=[source], translations=[formal], repairs=[good])
    assert result["pairs"][0]["target"] == good
    assert result["repair_overlays"][0]["status"] == "accepted"


def test_mixed_residue_translated_word_is_not_auto_adopted(tmp_path, monkeypatch):
    glossary = [_glossary_entry("iGhetti", "伊盖蒂人")]
    source = "The iGhetti's ship landed near the harbor at dusk."
    formal = "黄昏时分，iGhetti的飞船降落在港湾附近。"
    candidate = "黄昏时分，伊盖蒂人的飞船降落在港湾附近。"
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-857-ighetti",
        sources=[source], translations=[formal], repairs=[candidate],
        glossary=glossary)
    assert result["pairs"][0]["target"] == formal
    overlay = result["repair_overlays"][0]
    assert overlay["status"] == "needs_review"
    assert overlay["repair_decisions"][0]["status"] == "needs_review"
    assert any(f.get("kind") == "glossary_source_leak"
               and not f.get("resolved") for f in result["findings"])


def test_content_loss_guard_rules():
    assert repair.content_loss("这里有 2 个例子。", "这里有两个例子。", "简体中文") is True
    assert repair.content_loss("这里有 2 个例子。", "这里有 2 个例子。", "简体中文") is False
    assert repair.content_loss("这里有 happiness 2 个例子。", "这里有 2 个例子。", "简体中文") is True
    assert repair.content_loss("这里有 happiness 2 个例子。", "这里有 happiness 2 个例子。", "简体中文") is False
    assert repair.content_loss("Hello 世界 3", "Hello 3", "English") is True
    assert repair.content_loss("Hello 世界 3", "Hello 世界 4", "English") is True
    assert repair.content_loss("Hello 世界 3", "Hello 世界 3!", "English") is False


def test_non_ascii_latin_words_are_protected():
    assert repair.content_loss("Il va à Paris.", "Il va Paris.", "简体中文") is True
    assert repair.content_loss("她点了 café。", "她点了 caf。", "简体中文") is True
    composed, decomposed = "她点了 caf\u00e9。", "她点了 cafe\u0301。"
    assert repair.content_loss(composed, decomposed, "简体中文") is False
    assert repair.content_loss(decomposed, composed, "简体中文") is False
    assert repair.content_loss("使用DNA检测", "使用检测", "简体中文") is True
    assert repair.content_loss("使用DNA检测", "使用DNA检测", "简体中文") is False


def test_oc34_end_to_end_latin_accent_loss_goes_to_review(tmp_path, monkeypatch):
    source = "The library note quotes “Il va à Paris” in French."
    formal = "书库的注释中引用了“Il va à Paris”这句法语。"
    candidate = "图书馆的注释中引用了“Il va Paris”这句法语。"
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-oc34-accent",
        sources=[source], translations=[formal], repairs=[candidate],
        glossary=[_glossary_entry("library", "图书馆")])
    assert result["pairs"][0]["target"] == formal
    overlay = result["repair_overlays"][0]
    assert overlay["status"] == "needs_review"
    assert overlay["repair_decisions"][0]["reason"] == "content_loss"
    assert any(f.get("segment_index") == 0 and not f.get("resolved")
               for f in result["findings"])


def test_copy_through_segments_are_auto_repaired(tmp_path, monkeypatch):
    pairs = [
        ("Space has become an important component of economic development.",
         "太空已成为经济发展的重要组成部分。"),
        ("The Cat Sat",
         "猫坐着。"),
        ("A full English reference title stays as it is.",
         "完整的英文参考文献标题保持原样。"),
        ("Eine kurze deutsche Referenz bleibt unverändert.",
         "一条简短的德文参考文献保持不变。"),
    ]
    sources = [source for source, _ in pairs]
    repairs = [target for _, target in pairs]
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-copy-through",
        sources=sources, translations=list(sources), repairs=repairs)
    assert [pair["target"] for pair in result["pairs"]] == repairs
    overlay = result["repair_overlays"][0]
    assert overlay["status"] == "accepted"
    assert all(decision["status"] == "accepted"
               for decision in overlay["repair_decisions"])


def test_content_loss_repairs_still_go_to_review(tmp_path, monkeypatch):
    cases = [
        ("The library note quotes “Il va à Paris” in French.",
         "书库的注释中引用了“Il va à Paris”这句法语。",
         "图书馆的注释中引用了“Il va Paris”这句法语。"),
        ("There are 2 examples and 5 notes.",
         "共有 2 个 examples，以及五条笔记。",
         "共有两个 examples，以及五条笔记。"),
        ("The method uses DNA testing.",
         "使用 DNA testing 检测。",
         "使用检测。"),
    ]
    sources = [source for source, _, _ in cases]
    formals = [formal for _, formal, _ in cases]
    repairs = [candidate for _, _, candidate in cases]
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-content-loss-review",
        sources=sources, translations=formals, repairs=repairs,
        glossary=[_glossary_entry("library", "图书馆")])
    assert [pair["target"] for pair in result["pairs"]] == formals
    overlay = result["repair_overlays"][0]
    assert overlay["status"] == "needs_review"
    assert all(decision["status"] == "needs_review"
               and decision["reason"] == "content_loss"
               for decision in overlay["repair_decisions"])


def test_copy_through_guard_does_not_auto_rewrite_marked_segments(tmp_path, monkeypatch):
    preserve = models.normalize_glossary_entry({
        "source": "IMPORTANT NOTICE", "target": "IMPORTANT NOTICE",
        "preferred": "IMPORTANT NOTICE", "behavior": "preserve",
        "status": "locked", "scope": "document"})
    assert preserve is not None
    sources = ["IMPORTANT NOTICE", "Albert Einstein", "print(x)"]
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-marked-segments",
        sources=sources, translations=list(sources),
        repairs=["重要通知", "阿尔伯特·爱因斯坦", "打印(x)"],
        glossary=[preserve])
    assert [pair["target"] for pair in result["pairs"]] == sources
    overlay = result["repair_overlays"][0]
    # The locked "keep" term raises no alert at all, so its rewrite is refused
    # outright; the unmarked name and code are alerted and wait for a person.
    assert [(d["segment_index"], d["status"], d["reason"])
            for d in overlay["repair_decisions"]] == [
        (0, "rejected", "not_alerted"),
        (1, "needs_review", "content_loss"),
        (2, "needs_review", "content_loss")]


def test_needs_review_overlay_keeps_only_other_accepted_segments():
    overlay = repair.create_overlay(
        ["旧一", "旧二"], ["新一", "新二"], [{"segment_index": 0}, {"segment_index": 1}],
        "deterministic", sources=["s1", "s2"], finding_segment_ids=[0, 1],
        repair_decisions=[
            {"segment_index": 0, "status": "needs_review", "reason": "content_loss",
             "candidate": "新一"},
            {"segment_index": 1, "status": "accepted"},
        ])
    overlay = repair.evaluate_overlay(overlay, [])
    assert overlay["status"] == "needs_review"
    assert overlay["reason"] == "content_loss"
    assert repair.promoted_targets(overlay) == ["旧一", "新二"]


def test_delivery_candidate_guard_keeps_formal_on_content_loss(monkeypatch):
    source = "There are 3 examples."
    formal = "这里有 3 个 example。"
    bad = "这里有个例子。"
    good = "这里有 3 个 example，共三条。"
    monkeypatch.setattr(core, "translate_batch", lambda *a, **k: [formal])
    monkeypatch.setattr(core, "check_translation_batch", lambda *a, **k: [
        {"severity": "actionable", "segment_index": 0, "category": "check", "reason": "x"}])
    request = {"source": source, "context_prev": [], "context_next": []}

    monkeypatch.setattr(core, "repair_batch", lambda *a, **k: [bad])
    result = delivery._generate_candidate_text(
        request, "p", "k", "m", "简体中文", "", "", [], {})
    assert result["candidate_target"] == formal

    monkeypatch.setattr(core, "repair_batch", lambda *a, **k: [good])
    result = delivery._generate_candidate_text(
        request, "p", "k", "m", "简体中文", "", "", [], {})
    assert result["candidate_target"] == good


def test_delivery_candidate_guard_adopts_copy_through_repair(monkeypatch):
    source = "Space has become an important component of economic development."
    candidate = "太空已成为经济发展的重要组成部分。"
    monkeypatch.setattr(core, "translate_batch", lambda *a, **k: [source])
    monkeypatch.setattr(core, "check_translation_batch", lambda *a, **k: [
        {"severity": "actionable", "segment_index": 0,
         "category": "translation_completion", "reason": "x"}])
    request = {"source": source, "context_prev": [], "context_next": []}
    monkeypatch.setattr(core, "repair_batch", lambda *a, **k: [candidate])
    result = delivery._generate_candidate_text(
        request, "p", "k", "m", "简体中文", "", "", [], {})
    assert result["candidate_target"] == candidate


def test_invented_list_number_can_be_removed_but_real_digits_stay(tmp_path, monkeypatch):
    sources = ["The keeper lit the lamp.", "The ship carried 40 crates."]
    formals = ["1. 守灯人点亮了灯。", "2. 船上载着40只箱子。"]
    result = _run_translate(
        tmp_path, monkeypatch, job_id="repair-list-number", sources=sources,
        translations=formals, repairs=["守灯人点亮了灯。", "船上载着许多箱子。"])
    assert [(d["status"], d["reason"])
            for d in result["repair_overlays"][0]["repair_decisions"]] == [
        ("accepted", ""), ("needs_review", "content_loss")]
    both = _run_translate(
        tmp_path, monkeypatch, job_id="repair-list-numbers", sources=sources,
        translations=formals, repairs=["守灯人点亮了灯。", "船上载着40只箱子。"])
    assert [p["target"] for p in both["pairs"]] == ["守灯人点亮了灯。", "船上载着40只箱子。"]
