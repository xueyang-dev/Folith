"""#572 D2/D3: partial line/sentence leaks inside a translated segment."""
from __future__ import annotations

import pytest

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
    leak = [item for item in findings
            if item.get("severity") == "actionable"
            and item.get("category") in {
                "translation_completion", "source_language_residue"}]
    assert len(leak) == 1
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


# ---------------------------------------------------------------------------
# R3/Q-10: narrow #904 exemption parity and no over-broad line exemptions
# ---------------------------------------------------------------------------

def test_title_case_and_all_caps_sentences_are_reported():
    for line in (
        "This Study Has Limitations.",
        "IMPORTANT NOTICE",
        "This Is A Test",
        "The Cat Sat",
        "A Short English Title",
        "WORLD HEALTH ORGANIZATION",
        "The ratio a/b = 2.",
    ):
        source = f"The first line is translated.\n{line}"
        target = f"第一行已经翻译。\n{line}"
        findings = _partial(_find(source, target))
        assert findings, line


def test_single_structural_title_words_are_reported():
    for word in ("Test", "Example", "Note", "Warning", "Case", "Step",
                 "Exercise", "Problem", "Solution", "Box", "Listing",
                 "Algorithm", "Definition", "Theorem", "Lemma", "Proof",
                 "Remark"):
        source = f"The first line is translated.\n{word}"
        target = f"第一行已经翻译。\n{word}"
        findings = _partial(_find(source, target))
        assert findings, word


def test_preserve_term_only_exempts_its_own_fragment_not_the_whole_line():
    source = ("The first line is translated.\n"
              "Use the OpenAI model for this task.")
    target = "第一行已经翻译。\nUse the OpenAI model for this task."
    glossary = [{"source": "OpenAI", "target": "OpenAI",
                 "behavior": "preserve", "status": "locked"}]
    findings = _partial(_find(source, target, glossary=glossary))
    assert findings


def test_quote_line_is_not_wholesale_exempt():
    source = ("The first line is translated.\n"
              "He said “Hello” and left the room.")
    target = "第一行已经翻译。\nHe said “Hello” and left the room."
    findings = _partial(_find(source, target))
    assert findings


def _ratio_target(latin: int, han: int) -> tuple[str, str]:
    source = "The committee reviewed the proposal and the budget in detail."
    target = "委员会" + "x" * latin + "文" * han
    return source, target


def test_ratio_threshold_boundaries_054_055_056():
    cases = ((27, 20, False), (22, 15, True), (28, 19, True))
    for latin, han, expected in cases:
        source, target = _ratio_target(latin, han)
        findings = _partial(_find(source, target))
        assert bool(findings) is expected, (latin, han, findings)


def test_ratio_minimum_letter_boundary_11_vs_12():
    source = "The committee reviewed the proposal and the budget in detail."
    # 6/11 = 0.545 (below ratio and 11 letters), 7/12 = 0.583.
    assert _partial(_find(source, "委员会" + "x" * 6 + "文" * 2)) == []
    assert _partial(_find(source, "委员会" + "x" * 7 + "文" * 2))


def test_same_line_only_one_actionable_finding():
    source = ("The first line is translated.\n"
              "The second line stays in English.")
    target = "第一行已经翻译。\nThe second line stays in English."
    findings = core.check_translation_batch([source], [target], [], LANG)
    actionable = [item for item in findings
                  if item.get("severity") == "actionable"
                  and item.get("category") in {
                      "translation_completion", "source_language_residue"}]
    assert len(actionable) == 1


def test_inline_proper_name_and_model_names_do_not_trigger_ratio():
    cases = (
        ("The European Space Agency met today.",
         "European Space Agency 今天开会。"),
        ("The OpenAI GPT-4o mini model was released today.",
         "OpenAI GPT-4o mini 模型今天发布了。"),
        ("The function calls calculate_total_value now.",
         "函数现在调用 calculate_total_value。"),
    )
    for source, target in cases:
        assert _partial(_find(source, target)) == [], (source, target)


def test_inline_proper_names_do_not_hide_a_real_untranslated_clause():
    source = ("The European Space Agency met today.\n"
              "The second line stays in English.")
    target = "European Space Agency 今天开会。\nThe second line stays in English."
    findings = _partial(_find(source, target))
    assert findings
    assert "The second line stays in English." in findings[0]["detected_text"]


def test_source_counts_below_minimum_line_letters_is_not_ratio_flagged():
    source = "abc"
    target = "中文 xxxxxxxxxxxxxxxxxxxx"
    assert _find(source, target) == []


def test_model_name_does_not_hide_the_following_untranslated_clause():
    cases = (
        ("The team said OpenAI GPT-4o mini was released.",
         "团队说 OpenAI GPT-4o mini was released."),
        ("The team said OpenAI released today.",
         "团队说 OpenAI released today."),
        ("The team said the iPhone app crashed today.",
         "团队说 the iPhone app crashed today."),
        ("The OpenAI GPT-4o mini was released.",
         "这是中文。OpenAI GPT-4o mini was released."),
    )
    for source, target in cases:
        findings = _partial(_find(source, target))
        assert findings, (source, target)
        assert findings[0]["severity"] == "actionable"


# ---------------------------------------------------------------------------
# Known limitation (Q-15): Title Case ordinary titles are indistinguishable
# from proper names without a glossary/entity table, so partial_leak currently
# does not report them.  strict=True so fixing it later turns into an XPASS
# failure and forces this limitation note/test to be removed consciously.
# ---------------------------------------------------------------------------

@pytest.mark.xfail(
    strict=True,
    reason="Title Case ordinary title is treated as a proper name; needs glossary/entity evidence (known limitation, Q-15)")
@pytest.mark.parametrize("title", (
    "The Grand Design",
    "The Budget Review",
    "The Committee Approved",
))
def test_title_case_ordinary_titles_are_a_known_partial_leak_limitation(title):
    source = f"The team said {title}."
    target = f"团队说 {title}."
    assert _partial(_find(source, target))
