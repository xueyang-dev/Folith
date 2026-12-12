"""#889: a translation must not invent list / reference numbering.

Run 002's ``always`` run had 18 bibliography paragraphs (137–154) whose target
prefixes were ``1.`` … ``18.`` while the source had none.  The reviewer called
several of them ``reviewed_clean`` and deterministic QA stayed silent, so the
invented structure reached delivery.

These tests pin the deterministic check, the no-false-positive case for a
source that is already numbered, and the two prompts that tell the translator
and the reviewer not to add numbering.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import translation_evidence as evidence  # noqa: E402

REFERENCE = ("Smith, J. (2019). A study of things. Journal of Things, "
             "12(3), 45-67.")
TARGET_REFERENCE = ("1. 史密斯（2019）。事物研究。《事物杂志》，12(3)，45–67。")

TRANSLATOR_MARKER = "专业翻译人员"
REVIEW_MARKER = "独立的翻译审校专家"
KNOWLEDGE_MARKER = "翻译流知识抽取器"


def _added(source: str, target: str) -> List[str]:
    from folith import list_markers

    return list_markers.added_markers(source, target)


def _added_lang(source: str, target: str, target_lang: str) -> List[str]:
    from folith import list_markers

    return list_markers.added_markers(source, target, target_lang)


# ---------------------------------------------------------------------------
# The detector
# ---------------------------------------------------------------------------
def test_arabic_number_added_to_an_unnumbered_reference_is_detected():
    assert _added(REFERENCE, TARGET_REFERENCE) == ["1."]


@pytest.mark.parametrize("target", [
    "1) 史密斯（2019）。事物研究。",
    "1、史密斯（2019）。事物研究。",
    "[1] 史密斯（2019）。事物研究。",
    "(1) 史密斯（2019）。事物研究。",
    "（一）史密斯（2019）。事物研究。",
    "一、史密斯（2019）。事物研究。",
    "① 史密斯（2019）。事物研究。",
    "• 史密斯（2019）。事物研究。",
    "- 史密斯（2019）。事物研究。",
    "(a) 史密斯（2019）。事物研究。",
    "I. 史密斯（2019）。事物研究。",
])
def test_other_list_marker_shapes_are_detected(target):
    assert _added(REFERENCE, target), target


def test_single_roman_marker_is_reported_once():
    assert _added(REFERENCE, "I. 史密斯（2019）。事物研究。") == ["I."]


def test_chinese_dialogue_dash_is_not_a_bullet():
    assert _added_lang("——你好。", "— 你好。", "简体中文") == []
    assert _added_lang("——你好。", "——你好。", "简体中文") == []


def test_japanese_poetry_dash_is_not_a_bullet():
    assert _added_lang("春眠不觉晓", "— 春眠不觉晓", "日本語") == []


def test_chinese_target_still_detects_a_real_added_western_bullet():
    assert _added_lang("你好。", "- 你好。", "简体中文") == ["-"]
    assert _added_lang("你好。", "* 你好。", "简体中文") == ["*"]
    assert _added_lang("你好。", "• 你好。", "简体中文") == ["•"]


def test_normal_numbered_and_bulleted_lists_are_not_flagged():
    assert _added_lang("- item\n- item", "- item\n- item", "简体中文") == []
    assert _added_lang("1. item", "1) item", "简体中文") == []
    assert _added_lang("1. item", "1. item", "简体中文") == []


@pytest.mark.parametrize("source,target", [
    ("(i) item", "i. item"),
    ("i. item", "(i) item"),
    ("(I) item", "I. item"),
    ("(v) item", "v. item"),
])
def test_single_roman_bracket_delimiter_is_not_added(source, target):
    assert _added_lang(source, target, "简体中文") == []


def test_chinese_dialogue_does_not_reach_the_batch_finding():
    findings = core.check_translation_batch(
        ["——你好。"], ["— 你好。"], [], "简体中文")
    assert not [f for f in findings if f.get("kind") == "added_list_marker"]


@pytest.mark.parametrize("source,target", [
    ("i） item", "（i） item"),
    ("（i） item", "i） item"),
    ("i． item", "(i) item"),
    ("1） item", "(1) item"),
    ("a） item", "(a) item"),
    ("一） item", "（一） item"),
    # Chinese list numbering is normally written without a space after the
    # fullwidth delimiter; the same identity must survive both directions.
    ("i）史密斯（2019）。", "（i）史密斯（2019）。"),
    ("（i）史密斯（2019）。", "i）史密斯（2019）。"),
    ("i）史密斯（2019）。", "i） 史密斯（2019）。"),
    ("a）项目。", "(a) 项目。"),
    ("i．史密斯（2019）。", "(i) 史密斯（2019）。"),
])
def test_fullwidth_delimiters_are_equivalent(source, target):
    assert _added_lang(source, target, "简体中文") == []


@pytest.mark.parametrize("target,expected", [
    ("i） item", "i）"),
    ("i． item", "i．"),
    ("1） item", "1）"),
    ("a） item", "a）"),
    ("一） item", "一）"),
    ("i）史密斯（2019）。", "i）"),
    ("i．史密斯（2019）。", "i．"),
    ("a）项目。", "a）"),
    ("（i）史密斯（2019）。", "（i）"),
])
def test_fullwidth_markers_are_detected(target, expected):
    assert _added_lang(REFERENCE, target, "简体中文") == [expected]


@pytest.mark.parametrize("target", [
    "i.e. the example",
    "a.m. the morning",
    "i.e., the example",
])
def test_ascii_abbreviation_is_not_a_list_marker(target):
    assert _added_lang(REFERENCE, target, "简体中文") == []


@pytest.mark.parametrize("source,target", [
    ("Three people arrived.", "3 个人到达。"),
    ("The meeting is in December.", "12 月开会。"),
    ("One person arrived.", "1 人到达。"),
])
def test_cjk_body_number_measure_words_are_not_markers(source, target):
    assert _added_lang(source, target, "简体中文") == []


def test_western_space_number_list_still_detected():
    assert _added_lang("An item.", "1 item", "English") == ["1"]
    assert _added_lang("1 item", "1 item", "English") == []


def test_source_space_number_list_survives_cjk_target():
    assert _added_lang(
        "1 item\n2 item", "1. 项目\n2. 项目", "简体中文") == []
    assert _added_lang(
        "1 item\n2 item", "1. 项目\n3. 项目", "简体中文") == ["3."]


@pytest.mark.parametrize("lang", ["zh-Hant-TW", "zh-Hans-CN", "ja-JP", "ko-KR"])
def test_cjk_region_tags_do_not_report_dialogue_dash(lang):
    assert _added_lang("——你好。", "— 你好。", lang) == []


def test_western_target_dialogue_dash_is_still_a_bullet():
    assert _added_lang("——hello", "— hello", "en-GB") == ["—"]


def test_a_source_that_already_has_numbering_is_not_flagged():
    assert _added("1. " + REFERENCE, TARGET_REFERENCE) == []
    # The delimiter style may change without inventing a new number.
    assert _added("1. " + REFERENCE, "1) 史密斯（2019）。事物研究。") == []


def test_multiline_new_numbering_is_detected():
    source = "First entry.\nSecond entry."
    target = "1. 第一条。\n2. 第二条。"
    assert _added(source, target) == ["1.", "2."]


def test_numbers_inside_prose_are_not_line_markers():
    assert _added("In 2019 the study found a result.",
                  "2019 年，该研究得出了一个结果。") == []
    assert _added("See section 1 for details.",
                  "详见第 1 节。") == []
    assert _added("12.5 percent of the sample.",
                  "样本的 12.5%。") == []


def test_check_translation_batch_reports_added_numbering():
    findings = core.check_translation_batch(
        [REFERENCE], [TARGET_REFERENCE], [], "简体中文")
    markers = [f for f in findings if f.get("kind") == "added_list_marker"]
    assert markers, findings
    finding = markers[0]
    assert finding["severity"] == "actionable"
    assert finding["category"] == "format_integrity"
    assert "编号" in finding["summary"] or "列表" in finding["summary"]
    assert finding["target_span"] == "1."


def test_check_translation_batch_reports_added_fullwidth_numbering():
    findings = core.check_translation_batch(
        [REFERENCE], ["i） 史密斯（2019）。事物研究。"], [], "简体中文")
    markers = [f for f in findings if f.get("kind") == "added_list_marker"]
    assert [finding["target_span"] for finding in markers] == ["i）"]


def test_check_translation_batch_ignores_body_measure_numbers():
    for source, target in (
        ("Three people arrived.", "3 个人到达。"),
        ("The meeting is in December.", "12 月开会。"),
        ("One person arrived.", "1 人到达。"),
    ):
        findings = core.check_translation_batch(
            [source], [target], [], "简体中文")
        assert not [
            finding for finding in findings
            if finding.get("kind") == "added_list_marker"
        ], target


def test_check_translation_batch_does_not_report_source_numbering():
    findings = core.check_translation_batch(
        ["1. " + REFERENCE], [TARGET_REFERENCE], [], "简体中文")
    assert not [f for f in findings if f.get("kind") == "added_list_marker"]


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------
def test_translator_prompt_forbids_new_numbering():
    prompt = core._translator_system("", "", "简体中文")
    assert "原文本身的编号和数字须保留" in prompt
    assert "不要新增" in prompt and "编号" in prompt


def test_reviewer_prompt_forbids_new_numbering():
    calls: List[Dict[str, Any]] = []

    def reviewer(provider, api_key, model, system_prompt, user_prompt, **kwargs):
        calls.append({"system": system_prompt, "user": user_prompt})
        return json.dumps({"findings": [], "evidence_requests": []},
                          ensure_ascii=False)

    index = evidence.TranslationEvidenceIndex(
        [REFERENCE],
        [{"source": REFERENCE, "target": TARGET_REFERENCE,
          "initial_target": TARGET_REFERENCE}],
        [], {}, {}, [], [])
    evidence.review_translation_batch_with_evidence(
        [REFERENCE], [TARGET_REFERENCE], "", "", "简体中文",
        "p", "k", "m", index, call_llm=reviewer, segment_ids=[0])
    assert calls
    assert evidence.LIST_MARKER_REVIEW_RULE in calls[0]["system"]
    assert "不得" in evidence.LIST_MARKER_REVIEW_RULE
    assert "编号" in evidence.LIST_MARKER_REVIEW_RULE


# ---------------------------------------------------------------------------
# Production path: the finding survives a clean review
# ---------------------------------------------------------------------------
class _Provider:
    def __init__(self) -> None:
        self.review_calls = 0

    def __call__(self, provider, api_key, model, system_prompt, user_prompt,
                 temperature=0.1, **kwargs):
        system = system_prompt or ""
        if REVIEW_MARKER in system:
            self.review_calls += 1
            return json.dumps({"findings": [], "evidence_requests": []},
                              ensure_ascii=False)
        if KNOWLEDGE_MARKER in system:
            return "[]"
        if TRANSLATOR_MARKER in system:
            return json.dumps([TARGET_REFERENCE], ensure_ascii=False)
        return json.dumps([], ensure_ascii=False)


def test_a_clean_review_does_not_clear_the_added_numbering(tmp_path):
    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("references.txt")
    state.update({
        "paras": [REFERENCE],
        "target_lang": "简体中文",
        "pairs": [],
        "style_rules": "",
        "review_mode": "risk_selective",
        "glossary_frozen": {"entries": [], "glossary_hash": ""},
    })
    provider = _Provider()
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, "list-marker-job", [], "Benchmark", "key", "model",
            "简体中文", "", enable_review=True, use_tm=False, batch_size=1,
            max_batch_chars=100000, translation_concurrency=1,
            review_mode="risk_selective")
    finally:
        core.call_llm = original

    markers = [f for f in state.get("findings") or []
               if isinstance(f, dict) and f.get("kind") == "added_list_marker"]
    assert markers, state.get("findings")
    assert provider.review_calls >= 1, "an actionable finding forces review"
    pair = state["pairs"][0]
    assert pair["target"] == TARGET_REFERENCE
    assert pair["review_status"] == "reviewed_with_findings"
    assert pair["reviewed"] is False
