"""#572 D2/D3: partial line/sentence leaks inside a translated segment."""
from __future__ import annotations

import core
from folith import review_gate
from folith.partial_leak import findings_for_segment

LANG = "简体中文"


def _find(source, target, *, glossary=(), lang=LANG):
    return findings_for_segment(0, source, target, lang, glossary=glossary)


def _partial(findings):
    return [item for item in findings if item.get("kind") == "partial_leak"]


def test_copied_line_inside_a_translated_segment_is_actionable():
    source = ("The first line is translated.\n"
              "The second line stays in English.")
    target = "第一行已经翻译。\nThe second line stays in English."
    findings = _find(source, target)
    assert len(_partial(findings)) == 1
    finding = _partial(findings)[0]
    assert finding["severity"] == "actionable"
    assert finding["category"] == "translation_completion"
    assert "The second line stays in English." in finding["detected_text"]


def test_copied_heading_with_dot_leaders_is_actionable():
    source = "Chapter One……… 1\nThe chapter explains the method."
    target = "Chapter One……… 1\n本章解释方法。"
    findings = _find(source, target)
    assert len(_partial(findings)) == 1
    assert "Chapter One" in _partial(findings)[0]["detected_text"]


def test_one_word_heading_is_not_exempt_as_a_proper_noun():
    source = "Introduction\nThe method follows."
    target = "Introduction\n方法如下。"
    findings = _find(source, target)
    assert len(_partial(findings)) == 1
    assert _partial(findings)[0]["detected_text"] == "Introduction"


def test_source_script_fragment_ratio_over_threshold_is_actionable():
    source = ("The committee reviewed the proposal, the budget, and the "
              "timeline in detail.")
    target = "委员会审阅了提案、预算以及 timeline in detail。"
    findings = _find(source, target)
    partial = _partial(findings)
    assert len(partial) == 1
    assert partial[0]["severity"] == "actionable"
    assert "source_script_ratio" in partial[0]["reason"] or "比例" in partial[0]["summary"]


def test_fully_translated_segment_has_no_partial_leak():
    source = "The first line is translated.\nThe second line is translated."
    target = "第一行已经翻译。\n第二行也已经翻译。"
    assert _find(source, target) == []


def test_proper_name_line_is_exempt_and_not_counted_in_ratio():
    source = "The agency met today.\nEuropean Space Agency"
    target = "该机构今天开会。\nEuropean Space Agency"
    assert _find(source, target) == []


def test_code_identifier_line_is_exempt():
    source = "The script prints the value.\nprint(value)"
    target = "脚本打印该值。\nprint(value)"
    assert _find(source, target) == []


def test_url_and_number_only_lines_are_exempt():
    source = "The data is public.\nhttps://example.org/data"
    target = "数据是公开的。\nhttps://example.org/data"
    assert _find(source, target) == []


def test_whole_source_copy_is_left_to_the_existing_whole_segment_check():
    source = "The whole English paragraph is returned unchanged."
    target = source
    assert _find(source, target) == []


def test_frozen_preserve_entry_exempts_the_copied_line():
    source = "See the instrument below.\nEuropean Space Agency"
    target = "见下方文书。\nEuropean Space Agency"
    glossary = [{"source": "European Space Agency", "target": "European Space Agency",
                 "behavior": "preserve", "status": "locked"}]
    assert _find(source, target, glossary=glossary) == []


def test_short_translation_with_one_brand_is_not_ratio_flagged():
    source = "OpenAI released the model."
    target = "OpenAI 发布了该模型。"
    assert _find(source, target) == []


def test_partial_leak_enters_review_as_actionable_finding():
    source = ("The first line is translated.\n"
              "The second line stays in English.")
    target = "第一行已经翻译。\nThe second line stays in English."
    findings = core.check_translation_batch([source], [target], [], LANG)
    partial = _partial(findings)
    assert partial and partial[0]["severity"] == "actionable"
    signals = review_gate.batch_signals_from_context(
        findings=findings,
        batch_pairs=[{"source": source, "target": target}],
        segment_ids=[0])
    assert review_gate.should_run_independent_review(signals)[0] is True


def test_target_with_only_source_script_is_ratio_flagged():
    source = ("The committee reviewed the proposal, the budget, and the timeline "
              "in considerable detail.")
    target = "The committee reviewed the proposal and the budget."
    findings = _find(source, target)
    partial = _partial(findings)
    assert partial and partial[0]["severity"] == "actionable"
    assert "source_script_ratio" in partial[0]["reason"]
