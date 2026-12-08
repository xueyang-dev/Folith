"""Tests for #793 deterministic Chinese literary style & pollution QA checks."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import zh_literary_qa as zqa  # noqa: E402
from folith.engine import quality_tuning as qt  # noqa: E402

LITERARY_PROFILE = {"domain": "文学", "genre": "长篇小说"}
MEMOIR_PROFILE = {"domain": "自然文学", "genre": "回忆录"}
ACADEMIC_PROFILE = {"domain": "计算机科学", "genre": "学术论文"}
TECHNICAL_PROFILE = {"domain": "软件工程", "genre": "技术手册"}
LEGAL_PROFILE = {"domain": "法学", "genre": "法律合同"}
BUSINESS_PROFILE = {"domain": "商业", "genre": "商业报告"}


# ---------------------------------------------------------------------------
# Rule 1: duplicate em-dash pollution
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,expected_span", [
    ("Dear Philip —", "亲爱的菲利普—— ——", "—— ——"),
    ("Wait —", "等等——  ——", "——  ——"),
    ("Pause —", "停顿———", "———"),
    ("Silence —", "沉默————", "————"),
])
def test_duplicate_em_dash_detects_pollution(src, tgt, expected_span):
    findings = zqa.check_duplicate_em_dash(src, tgt, "简体中文", 0)
    assert len(findings) == 1
    f = findings[0]
    assert f["kind"] == "duplicate_em_dash"
    assert f["severity"] == "actionable"
    assert f["category"] == "style_and_formatting"
    assert f["detector"] == "Chinese Literary QA"
    assert f["target_span"] == expected_span
    assert f["reason"]


def test_duplicate_em_dash_exempts_clean_and_source_matched():
    # Standard single Chinese double em-dash is clean.
    assert zqa.check_duplicate_em_dash("Dear Philip —", "亲爱的菲利普——", "简体中文", 0) == []
    assert zqa.check_duplicate_em_dash(
        "He paused — briefly — and left.",
        "他停顿了一下——很短暂——然后离开了。",
        "简体中文", 0,
    ) == []
    # When the source itself contains duplicate em-dashes, do not false-positive.
    assert zqa.check_duplicate_em_dash("Dear Philip — —", "亲爱的菲利普—— ——", "简体中文", 0) == []
    assert zqa.check_duplicate_em_dash("Pause ———", "停顿———", "简体中文", 0) == []
    # Non-Chinese target is never checked.
    assert zqa.check_duplicate_em_dash("Dear Philip —", "Dear Philip —— ——", "English", 0) == []


def test_duplicate_em_dash_applies_outside_literary_domain():
    # Rule 1 applies to all Chinese targets, including academic/technical docs.
    findings = core.check_translation_batch(
        ["Note —"], ["说明—— ——"], [], "简体中文",
        document_profile=ACADEMIC_PROFILE,
    )
    assert any(f.get("kind") == "duplicate_em_dash" for f in findings)


# ---------------------------------------------------------------------------
# Rule 2: heading bilingual gloss & untranslated Latin heading
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,expected_span,expected_src_span", [
    ("Part One: War in Heaven —", "第一部分：War in Heaven（天堂之战）——",
     "War in Heaven（天堂之战）", "War in Heaven"),
    ("Tidelines —", "Tidelines（潮线）——", "Tidelines（潮线）", "Tidelines"),
    ("Chapter 3: The Storm", "第三章：The Storm (风暴)", "The Storm (风暴)", "The Storm"),
])
def test_heading_bilingual_gloss_detects_793_samples(src, tgt, expected_span, expected_src_span):
    findings = zqa.check_heading_bilingual_gloss(src, tgt, "简体中文", 2)
    assert len(findings) == 1
    f = findings[0]
    assert f["segment_index"] == 2
    assert f["kind"] == "heading_bilingual_gloss"
    assert f["severity"] == "actionable"
    assert f["category"] == "style_and_formatting"
    assert f["detector"] == "Chinese Literary QA"
    assert f["target_span"] == expected_span
    assert f["source_span"] == expected_src_span
    assert f["reason"]


def test_heading_bilingual_gloss_respects_section_profile_and_exemptions():
    # Explicit heading section_profile triggers even without heuristic markers.
    findings = zqa.check_heading_bilingual_gloss(
        "The shore", "The shore（海岸）", "简体中文", 0,
        section_profile={"role": "heading"},
    )
    assert len(findings) == 1
    assert findings[0]["kind"] == "heading_bilingual_gloss"

    # Source already containing corresponding parenthetical gloss is allowed.
    assert zqa.check_heading_bilingual_gloss(
        "Tidelines (潮线)", "Tidelines（潮线）", "简体中文", 0,
    ) == []
    assert zqa.check_heading_bilingual_gloss(
        "Tidelines (A Memoir)", "Tidelines（回忆录）", "简体中文", 0,
    ) == []

    # Acronym expansion or appendix letter in headings does not false-positive.
    assert zqa.check_heading_bilingual_gloss(
        "Chapter 1: AI", "第一章：AI（人工智能）", "简体中文", 0,
    ) == []
    assert zqa.check_heading_bilingual_gloss(
        "Appendix A", "附录 A（术语表）", "简体中文", 0,
    ) == []

    # Clean translated heading does not fire.
    assert zqa.check_heading_bilingual_gloss(
        "Part One: War in Heaven", "第一部分：天堂之战", "简体中文", 0,
    ) == []


def test_untranslated_heading_detects_793_sample_and_variants():
    findings = zqa.check_untranslated_heading("Easy jets", "Easy jets ——", "简体中文", 3)
    assert len(findings) == 1
    f = findings[0]
    assert f["segment_index"] == 3
    assert f["kind"] == "untranslated_heading"
    assert f["severity"] == "actionable"
    assert f["category"] == "translation_completion"
    assert f["detector"] == "Chinese Literary QA"
    assert f["source_span"] == "Easy jets"
    assert f["target_span"] == "Easy jets ——"
    assert f["reason"]

    # Chapter prefix translated, title body still untranslated English.
    prefixed = zqa.check_untranslated_heading(
        "Part One: War in Heaven", "第一部分：War in Heaven ——", "简体中文", 0,
    )
    assert len(prefixed) == 1
    assert prefixed[0]["kind"] == "untranslated_heading"


def test_untranslated_heading_exemptions():
    # Translated heading / Roman numerals / empty target.
    assert zqa.check_untranslated_heading("Chapter IV", "第四章", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("Chapter IV", "第四章 IV", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("Part I", "", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("Part I", "第一部分", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("IV", "IV ——", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("2024", "2024 ——", "简体中文", 0) == []

    # URL / DOI / email.
    assert zqa.check_untranslated_heading(
        "https://example.com", "https://example.com ——", "简体中文", 0,
    ) == []
    assert zqa.check_untranslated_heading(
        "10.1234/abc.efg", "10.1234/abc.efg ——", "简体中文", 0,
    ) == []
    assert zqa.check_untranslated_heading(
        "editor@example.com", "editor@example.com ——", "简体中文", 0,
    ) == []

    # Locked preserve glossary entry matching whole source.
    locked_glossary = [{
        "source": "Easy jets", "target": "Easy jets",
        "behavior": "preserve", "status": "locked",
    }]
    assert zqa.check_untranslated_heading(
        "Easy jets", "Easy jets ——", "简体中文", 0, glossary=locked_glossary,
    ) == []
    batch_locked = core.check_translation_batch(
        ["Easy jets"], ["Easy jets ——"], locked_glossary, "简体中文",
    )
    assert not any(f.get("kind") == "untranslated_heading" for f in batch_locked)

    # Exact src == tgt is already reported by core's whole-segment copy-through
    # check; untranslated_heading must not emit a duplicate finding.
    assert zqa.check_untranslated_heading("Easy jets", "Easy jets", "简体中文", 0) == []
    batch_same = core.check_translation_batch(["Easy jets"], ["Easy jets"], [], "简体中文")
    tc_findings = [f for f in batch_same if f.get("category") == "translation_completion"]
    assert len(tc_findings) == 1
    assert tc_findings[0].get("kind") != "untranslated_heading"


# ---------------------------------------------------------------------------
# Rule 3: literary extraneous English parenthetical glosses
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,expected_span,expected_src_span", [
    ("The Strip is another tideline.", "条带区（Strip）是另一种潮线",
     "（Strip）", "Strip"),
    ("A few benders —", "几间棚屋（benders）——",
     "（benders）", "benders"),
    ("(They actually called themselves ‘Vinegar Rain’...",
     "（他们竟然自称‘醋雨’（Vinegar Rain）……",
     "（Vinegar Rain）", "Vinegar Rain"),
    ("(They actually called themselves ‘Vinegar Rain’)",
     "（他们竟然自称‘醋雨’（Vinegar Rain）",
     "（Vinegar Rain）", "Vinegar Rain"),
])
def test_literary_english_gloss_detects_793_samples(src, tgt, expected_span, expected_src_span):
    findings = zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 1, document_profile=LITERARY_PROFILE,
    )
    assert len(findings) == 1
    f = findings[0]
    assert f["segment_index"] == 1
    assert f["kind"] == "literary_english_gloss"
    assert f["severity"] == "actionable"
    assert f["category"] == "style_and_formatting"
    assert f["detector"] == "Chinese Literary QA"
    assert f["target_span"] == expected_span
    assert f["source_span"] == expected_src_span
    assert f["reason"]


@pytest.mark.parametrize("profile", [
    None,
    ACADEMIC_PROFILE,
    TECHNICAL_PROFILE,
    LEGAL_PROFILE,
    BUSINESS_PROFILE,
    {"domain": "文学", "genre": "学术专著"},
])
def test_literary_english_gloss_suppressed_for_non_literary_or_missing_profile(profile):
    src = "Gradient Descent is widely used in optimization."
    tgt = "梯度下降（Gradient Descent）在优化中被广泛使用。"
    assert zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, document_profile=profile,
    ) == []


def test_literary_english_gloss_supports_section_profile_and_explicit_flag():
    src = "The Strip is another tideline."
    tgt = "条带区（Strip）是另一种潮线"

    # Explicit literary=True enables even without document_profile.
    assert len(zqa.check_literary_english_gloss(src, tgt, "简体中文", 0, literary=True)) == 1
    # Section-level literary style enables it; section-level academic overrides document literary.
    assert len(zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, section_profile={"style": "literary"},
    )) == 1
    assert zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0,
        document_profile=LITERARY_PROFILE,
        section_profile={"style": "academic"},
    ) == []
    # Memoir profile also counts as literary.
    assert len(zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, document_profile=MEMOIR_PROFILE,
    )) == 1


@pytest.mark.parametrize("token", [
    "DNA", "AI", "GDP", "PDF", "HTTP", "UNESCO", "NASA",
    "ISO 9001", "Fig. 1", "p. 42", "et al.", "1980s", "vs.", "e.g.",
    "km/h", "m/s",
])
def test_literary_english_gloss_exempts_acronyms_codes_citations_and_decades(token):
    src = f"She mentioned {token} in her journal."
    tgt = f"她在日记中提到了相关内容（{token}）。"
    assert zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, document_profile=LITERARY_PROFILE,
    ) == []


def test_literary_english_gloss_exempts_source_parenthetical():
    assert zqa.check_literary_english_gloss(
        "The coastal marsh (Strip) is another tideline.",
        "沿海沼泽（Strip）是另一种潮线。",
        "简体中文", 0, document_profile=LITERARY_PROFILE,
    ) == []
    assert zqa.check_literary_english_gloss(
        "They built shelters (called benders) near the shore.",
        "他们在岸边搭起棚屋（benders）。",
        "简体中文", 0, document_profile=LITERARY_PROFILE,
    ) == []


# ---------------------------------------------------------------------------
# Rule 4: outer curly single quotes in Chinese targets
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,expected_span", [
    ("They called it ‘Vinegar Rain’.", "他们称它为‘醋雨’。", "‘醋雨’"),
    ("They walked through ‘the Old Town’.", "他们穿过‘the Old Town’。", "‘the Old Town’"),
    ("(They actually called themselves ‘Vinegar Rain’...",
     "（他们竟然自称‘醋雨’（Vinegar Rain）……", "‘醋雨’"),
    ("He muttered ‘it’s fine’.", "他嘟囔着‘it’s fine’。", "‘it’s fine’"),
])
def test_zh_curly_single_quote_detects_outer_single_quotes(src, tgt, expected_span):
    findings = zqa.check_zh_curly_single_quote(src, tgt, "简体中文", 0)
    assert len(findings) == 1
    f = findings[0]
    assert f["kind"] == "zh_curly_single_quote"
    assert f["severity"] == "actionable"
    assert f["category"] == "style_and_formatting"
    assert f["detector"] == "Chinese Literary QA"
    assert f["target_span"] == expected_span
    assert f["reason"]


def test_zh_curly_single_quote_exemptions():
    # Nested single quotes inside Chinese double quotes are standard and valid.
    assert zqa.check_zh_curly_single_quote(
        '“He said ‘yes’.”', "“他说‘好’。”", "简体中文", 0,
    ) == []
    assert zqa.check_zh_curly_single_quote(
        '“She called it ‘Vinegar Rain’ and laughed.”',
        "“她称之为‘醋雨’，然后笑了起来。”",
        "简体中文", 0,
    ) == []

    # English apostrophes / possessives (U+2019 without opening U+2018) are clean.
    assert zqa.check_zh_curly_single_quote(
        "Don’t say it’s O’Brien’s or the students’ fault.",
        "别说 don’t、it’s、O’Brien 或 students’ 有问题。",
        "简体中文", 0,
    ) == []

    # Traditional Chinese corner brackets: nested is clean, outer curly single quote is flagged.
    assert zqa.check_zh_curly_single_quote(
        "「He said ‘yes’.」", "「他說『好』。」", "繁体中文", 0,
    ) == []
    assert zqa.check_zh_curly_single_quote(
        "「He said ‘yes’.」", "「他說‘好’。」", "繁体中文", 0,
    ) == []
    trad_outer = zqa.check_zh_curly_single_quote(
        "They called it ‘Vinegar Rain’.", "他們自稱‘醋雨’。", "繁体中文", 0,
    )
    assert len(trad_outer) == 1
    assert trad_outer[0]["kind"] == "zh_curly_single_quote"

    # Non-Chinese targets (e.g. British English using ‘...’) must never trigger.
    assert zqa.check_zh_curly_single_quote(
        "He said ‘the Old Town’.", "He said ‘the Old Town’.", "English", 0,
    ) == []
    assert zqa.check_zh_curly_single_quote(
        "He said ‘the Old Town’.", "He said ‘the Old Town’.", "en-GB", 0,
    ) == []


def test_zh_curly_single_quote_flags_only_outer_when_mixed_with_nested():
    tgt = "“他说‘好’。”后来他们自称‘醋雨’。"
    findings = zqa.check_zh_curly_single_quote("...", tgt, "简体中文", 0)
    assert [f["target_span"] for f in findings] == ["‘醋雨’"]


# ---------------------------------------------------------------------------
# Integration: quality_tuning.check_quality_rules & core.check_translation_batch
# ---------------------------------------------------------------------------

def test_quality_tuning_check_quality_rules_orchestrates_existing_and_new_rules():
    # Quote preservation still runs via check_quality_rules.
    quote_findings = qt.check_quality_rules(
        "“You must leave.”", "你必须离开。", "简体中文", 0,
    )
    assert any(f.get("kind") == "quote_missing" for f in quote_findings)

    # Partial copy-through still runs via check_quality_rules.
    leak_findings = qt.check_quality_rules(
        "She walked into the room and realized that nobody was waiting for her there.",
        "她走进房间，and realized that nobody was waiting for her there。",
        "简体中文", 0,
    )
    assert any(f.get("kind") == "partial_copy_through" for f in leak_findings)

    # Chinese literary QA runs when document_profile is literary.
    lit_findings = qt.check_quality_rules(
        "The Strip is another tideline.",
        "条带区（Strip）是另一种潮线",
        "简体中文", 0,
        document_profile=LITERARY_PROFILE,
    )
    assert any(f.get("kind") == "literary_english_gloss" for f in lit_findings)


def test_core_check_translation_batch_end_to_end_793_samples():
    sources = [
        "Part One: War in Heaven —",
        "Tidelines —",
        "Easy jets",
        "Dear Philip —",
        "The Strip is another tideline.",
        "A few benders —",
        "(They actually called themselves ‘Vinegar Rain’...",
        "They wandered through ‘the Old Town’.",
    ]
    targets = [
        "第一部分：War in Heaven（天堂之战）——",
        "Tidelines（潮线）——",
        "Easy jets ——",
        "亲爱的菲利普—— ——",
        "条带区（Strip）是另一种潮线",
        "几间棚屋（benders）——",
        "（他们竟然自称‘醋雨’（Vinegar Rain）……",
        "他们穿过‘the Old Town’。",
    ]

    findings = core.check_translation_batch(
        sources, targets, [], "简体中文", document_profile=LITERARY_PROFILE,
    )
    by_seg = {}
    for item in findings:
        if item.get("detector") == "Chinese Literary QA":
            by_seg.setdefault(item["segment_index"], []).append(item)

    assert [f["kind"] for f in by_seg[0]] == ["heading_bilingual_gloss"]
    assert [f["kind"] for f in by_seg[1]] == ["heading_bilingual_gloss"]
    assert [f["kind"] for f in by_seg[2]] == ["untranslated_heading"]
    assert [f["kind"] for f in by_seg[3]] == ["duplicate_em_dash"]
    assert [f["kind"] for f in by_seg[4]] == ["literary_english_gloss"]
    assert [f["kind"] for f in by_seg[5]] == ["literary_english_gloss"]
    assert {f["kind"] for f in by_seg[6]} == {"literary_english_gloss", "zh_curly_single_quote"}
    assert [f["kind"] for f in by_seg[7]] == ["zh_curly_single_quote"]


def test_core_check_translation_batch_academic_and_default_backward_compat():
    src = ["Gradient Descent is a first-order iterative optimization algorithm."]
    tgt = ["梯度下降（Gradient Descent）是一种一阶迭代优化算法。"]

    # Default call without document_profile stays backward-compatible and quiet on glosses.
    default_findings = core.check_translation_batch(src, tgt, [], "简体中文")
    assert not any(f.get("kind") == "literary_english_gloss" for f in default_findings)

    # Academic document_profile also suppresses literary_english_gloss.
    academic_findings = core.check_translation_batch(
        src, tgt, [], "简体中文", document_profile=ACADEMIC_PROFILE,
    )
    assert not any(f.get("kind") == "literary_english_gloss" for f in academic_findings)


def test_translate_stage_forwards_document_profile_to_deterministic_qa(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    seen_profiles = []
    real_check = core.check_translation_batch

    def _spy(*args, **kwargs):
        seen_profiles.append(kwargs.get("document_profile"))
        return real_check(*args, **kwargs)

    def _fake_llm(provider, api_key, model, system_prompt, user_prompt, **kwargs):
        if "问题清单" in (user_prompt or ""):
            return json.dumps(["条带区是另一种潮线。"], ensure_ascii=False)
        if "专业翻译人员" in (system_prompt or ""):
            return json.dumps(["条带区（Strip）是另一种潮线"], ensure_ascii=False)
        return "[]"

    monkeypatch.setattr(core, "check_translation_batch", _spy)
    monkeypatch.setattr(core, "call_llm", _fake_llm)

    state = core.new_job_state("novel.txt")
    state["paras"] = ["The Strip is another tideline."]
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["document_profile"] = dict(LITERARY_PROFILE)
    state["style_rules"] = ""

    core.translate_stage(
        state, "job-793-lit", [], "Benchmark", "key", "model",
        "简体中文", "", enable_review=False, use_tm=False,
        document_profile=dict(LITERARY_PROFILE),
        batch_size=1, max_batch_chars=10000, translation_concurrency=1,
    )
    assert seen_profiles
    assert all(p == LITERARY_PROFILE for p in seen_profiles)
    # Deterministic QA flagged 条带区（Strip） and auto-repaired it to the clean target.
    assert state["pairs"][0]["target"] == "条带区是另一种潮线。"
