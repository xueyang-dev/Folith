"""Tests for #867 deterministic metalinguistic-span protection."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import metalinguistic as meta  # noqa: E402
from folith import models, terminology  # noqa: E402
from folith.document_profile import profile_document  # noqa: E402
from folith.engine import quality_tuning as qt  # noqa: E402


#: Six positive sentences and six ordinary-quote negatives: the acceptance
#: sample for #867.  Recall and false-positive counts are asserted below.
POSITIVE_SAMPLE = [
    ("The hashtag #MeToo changed the conversation.", "#MeToo"),
    ("She called it the word “serendipity.”", "serendipity"),
    ("The term “code-switching” describes a common practice.", "code-switching"),
    ("“Swing” means a particular rhythm here.", "Swing"),
    ("He used the Yiddish word “chutzpah” at dinner.", "chutzpah"),
    ("The sign read “teh” (sic).", "teh"),
    ("The author deliberately misspelled “Amerika.”", "Amerika"),
    ("“酷儿”这个词在中文里很常见。", "酷儿"),
]

NEGATIVE_SAMPLE = [
    "“I’m leaving,” she said.",
    "The novel “Beloved” won the prize.",
    "The word count is 500.",
    "Visit https://example.com/page#section for details.",
    "#include <stdio.h>",
    "A “quoted phrase” appears in the middle.",
    "The chapter title is “The Storm”.",
    "He said, “Call me tomorrow.”",
]


@pytest.mark.parametrize("text,expected", POSITIVE_SAMPLE)
def test_detects_metalinguistic_spans(text, expected):
    candidates = meta.extract_candidates(text)
    assert expected in [item["text"] for item in candidates]


@pytest.mark.parametrize("text", NEGATIVE_SAMPLE)
def test_ordinary_quotes_are_not_metalinguistic(text):
    assert meta.extract_candidates(text) == []


def test_detection_sample_recall_and_false_positive_counts():
    # Small acceptance sample: 8 positive / 8 negative sentences.
    positive_hits = sum(
        1 for text, expected in POSITIVE_SAMPLE
        if expected in [item["text"] for item in meta.extract_candidates(text)]
    )
    false_positives = sum(
        1 for text in NEGATIVE_SAMPLE if meta.extract_candidates(text)
    )
    assert positive_hits == len(POSITIVE_SAMPLE), "recall must be 8/8"
    assert false_positives == 0, "ordinary quotes must stay at 0 false positives"


def test_hashtag_detection_skips_urls_markdown_and_code():
    assert [item["text"] for item in meta.extract_candidates(
        "Use #BlackLivesMatter and #MeToo together.")] == [
            "#BlackLivesMatter", "#MeToo"]
    for text in (
        "https://example.com/page#section",
        "# Heading with a space",
        "#include <stdio.h>",
        "C# and F# are languages.",
    ):
        assert meta.extract_candidates(text) == [], text


def test_quoted_term_frames_and_foreign_words():
    cases = {
        "The word “serendipity” is hard to translate.": "serendipity",
        "The term ‘code-switching’ is common.": "code-switching",
        "“Swing” refers to a rhythm.": "Swing",
        "The French word “amour” stayed in the text.": "amour",
    }
    for text, expected in cases.items():
        assert expected in [item["text"] for item in meta.extract_candidates(text)]


def test_unquoted_word_frame_and_italic_markup():
    assert [item["text"] for item in meta.extract_candidates(
        "He wrote the word serendipity means a happy accident.")] == [
            "serendipity"]
    assert [item["text"] for item in meta.extract_candidates(
        "The term <i>code-switching</i> means alternating languages.")] == [
            "code-switching"]
    assert [item["text"] for item in meta.extract_candidates(
        "The word *serendipity* means a happy accident.")] == ["serendipity"]
    # Unquoted ``word count`` is ordinary prose, and plain emphasis is not a term.
    assert meta.extract_candidates("The word count means nothing here.") == []
    assert meta.extract_candidates("<i>Really</i> important.") == []


def test_case_contrast_requires_a_capitalisation_comment():
    text = 'The poem uses "Swing" with a capital S, not swing.'
    assert [item["text"] for item in meta.extract_candidates(text)] == [
        "Swing", "swing"]
    # Same pair without a capitalisation comment is ordinary prose.
    assert meta.extract_candidates('He said "Swing" and then swing.') == []
    # An explicitly all-lowercase example line is protected as written.
    assert [item["text"] for item in meta.extract_candidates(
        "The line is all lowercase: “and the rain fell”.")] == ["and the rain fell"]
    assert [item["text"] for item in meta.extract_candidates(
        "全部小写：“and the rain fell”")] == ["and the rain fell"]


def test_candidates_carry_stable_kind_and_confidence():
    candidates = meta.extract_candidates("The sign read “teh” (sic).")
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["kind"] == "misspelling"
    assert candidate["confidence"] > 0.5
    assert candidate["schema_version"] == meta.SCHEMA_VERSION
    assert candidate["reason"]


# ---------------------------------------------------------------------------
# QA: protected span missing / rewritten
# ---------------------------------------------------------------------------

def test_qa_flags_dropped_quoted_word_and_allows_parenthetical_gloss():
    src = "She called it the word “serendipity.”"
    dropped = meta.check_metalinguistic_preservation(
        src, "她称之为“机缘巧合”。", "简体中文", 3, enabled=True)
    assert len(dropped) == 1
    finding = dropped[0]
    assert finding["segment_index"] == 3
    assert finding["kind"] == "metalinguistic_dropped"
    assert finding["severity"] == "actionable"
    assert finding["category"] == "translation_completion"
    assert finding["detector"] == "Metalinguistic QA"
    assert finding["source_span"] == "serendipity"
    assert finding["metalinguistic_kind"] == "quoted_term"

    kept = meta.check_metalinguistic_preservation(
        src, "她称之为“serendipity”（机缘巧合）。", "简体中文", 3, enabled=True)
    assert kept == []


def test_qa_flags_rewritten_hashtag():
    assert meta.check_metalinguistic_preservation(
        "The hashtag #MeToo changed the conversation.",
        "话题标签#我也是改变了对话。",
        "简体中文", 0, enabled=True,
    )[0]["metalinguistic_kind"] == "hashtag"
    assert meta.check_metalinguistic_preservation(
        "The hashtag #MeToo changed the conversation.",
        "话题标签#MeToo改变了对话。",
        "简体中文", 0, enabled=True,
    ) == []


def test_qa_requires_both_forms_of_a_case_contrast():
    src = 'The poem uses "Swing" with a capital S, not swing.'
    findings = meta.check_metalinguistic_preservation(
        src, "诗中用了“Swing”，不是 swing。", "简体中文", 0, enabled=True)
    assert findings == []
    findings = meta.check_metalinguistic_preservation(
        src, "诗中用了“swing”。", "简体中文", 0, enabled=True)
    assert [item["source_span"] for item in findings] == ["Swing"]


def test_qa_is_silent_without_opt_in_and_for_ordinary_quotes():
    src = "She called it the word “serendipity.”"
    assert meta.check_metalinguistic_preservation(
        src, "她称之为“机缘巧合”。", "简体中文", 0, enabled=False) == []
    # Even when enabled, ordinary dialogue has no candidate and stays silent.
    assert meta.check_metalinguistic_preservation(
        "“Call me tomorrow,” she said.", "“明天给我打电话，”她说。",
        "简体中文", 0, enabled=True,
    ) == []


def test_qa_uses_profile_candidates_and_ignores_spans_absent_from_source():
    profile = {
        "metalinguistic_protection": True,
        "metalinguistic": [
            {"text": "serendipity", "kind": "quoted_term", "segment_index": 0},
            {"text": "chutzpah", "kind": "quoted_term", "segment_index": 1},
        ],
    }
    findings = meta.check_metalinguistic_preservation(
        "The word “serendipity” is hard to translate.",
        "“机缘巧合”很难翻译。", "简体中文", 0, document_profile=profile)
    assert [item["source_span"] for item in findings] == ["serendipity"]


# ---------------------------------------------------------------------------
# Profile schema & document-understanding stage
# ---------------------------------------------------------------------------

def test_document_profile_round_trips_metalinguistic_fields():
    raw = {
        "domain": "语言学",
        "metalinguistic_protection": True,
        "metalinguistic": [
            {"text": "#MeToo", "kind": "hashtag", "segment_index": 3},
            {"text": "serendipity", "kind": "quoted_term", "segment_index": 4},
        ],
    }
    profile = models.normalize_document_profile(raw)
    assert profile["metalinguistic_protection"] is True
    assert [item["text"] for item in profile["metalinguistic"]] == [
        "#MeToo", "serendipity"]

    default = models.normalize_document_profile({})
    assert default["metalinguistic"] == []
    assert default["metalinguistic_protection"] is False


def test_profile_stage_attaches_candidates_without_auto_enabling():
    def llm(_provider, _key, _model, _system, _user, **_kwargs):
        return json.dumps({
            "domain": "Linguistics", "genre": "Essay", "confidence": 0.9})

    profile, warnings = profile_document(
        ["The word “serendipity” is hard to translate.",
         "The hashtag #MeToo changed the conversation."],
        "test", "", "test", call_llm=llm,
    )
    assert warnings == []
    assert profile["metalinguistic_protection"] is False
    texts = {item["text"] for item in profile["metalinguistic"]}
    assert {"serendipity", "#MeToo"} <= texts


# ---------------------------------------------------------------------------
# Prompt plumbing: opt-in preserve entries
# ---------------------------------------------------------------------------

def _enabled_profile(texts, *, segment_index=0):
    return models.normalize_document_profile({
        "domain": "Linguistics",
        "metalinguistic_protection": True,
        "metalinguistic": [
            {"text": text, "kind": "quoted_term", "segment_index": segment_index}
            for text in texts
        ],
    })


def test_opt_in_adds_ephemeral_preserve_entries_to_selected_glossary():
    src = "She called it the word “serendipity.”"
    profile = _enabled_profile(["serendipity"])
    selected, _injected = terminology.select_glossary_for_segments(
        [src], [], profile)
    assert len(selected) == 1
    entry = selected[0]
    assert entry["behavior"] == "preserve"
    assert entry["status"] == "locked"
    assert entry["source"] == "serendipity"
    assert entry["id"].startswith("meta-")
    prompt_block = terminology.glossary_block(selected)
    assert "serendipity" in prompt_block
    assert "括号内补充译义" in prompt_block

    # The durable glossary argument is not mutated.
    durable = []
    terminology.select_glossary_for_segments([src], durable, profile)
    assert durable == []


def test_meta_preserve_is_scoped_to_the_candidate_segment():
    profile = _enabled_profile(["bank"], segment_index=0)
    candidate = "The word “bank” means a financial institution."
    ordinary = "I sat on the bank."

    selected, _ = terminology.select_glossary_for_segments(
        [candidate], [], profile, segment_ids=[0])
    assert [entry["source"] for entry in selected] == ["bank"]

    selected, _ = terminology.select_glossary_for_segments(
        [ordinary], [], profile, segment_ids=[1])
    assert selected == []

    # Mixed batch: a batch-wide preserve entry would also hit the ordinary
    # occurrence; the selector must not leak it onto that segment.
    selected, _ = terminology.select_glossary_for_segments(
        [candidate, ordinary], [], profile, segment_ids=[0, 1])
    assert selected == []


def test_qa_does_not_accept_a_protected_word_inside_a_longer_word():
    profile = _enabled_profile(["bank"])
    src = "She called it the word “bank.”"
    assert meta.check_metalinguistic_preservation(
        src, "她称之为“banker”。", "简体中文", 0,
        document_profile=profile)[0]["source_span"] == "bank"
    assert meta.check_metalinguistic_preservation(
        src, "她称之为“bank”（银行）。", "简体中文", 0,
        document_profile=profile) == []
    assert not meta.preserved_form_present("bank", "banker")
    assert meta.preserved_form_present("bank", "银行 bank 一词")
    assert meta.preserved_form_present("#MeToo", "话题标签#MeToo改变")


def test_qa_case_contrast_is_not_satisfied_by_another_inflection():
    profile = _enabled_profile(["Swing", "swing"])
    src = 'The poem uses "Swing" with a capital S, not swing.'
    findings = meta.check_metalinguistic_preservation(
        src, "Swinging and swings.", "简体中文", 0,
        document_profile=profile)
    assert {item["source_span"] for item in findings} == {"Swing", "swing"}
    assert meta.check_metalinguistic_preservation(
        src, "Swing and swing.", "简体中文", 0,
        document_profile=profile) == []


def test_opt_in_falls_back_to_batch_detection_when_profile_has_no_candidates():
    src = "The hashtag #MeToo changed the conversation."
    profile = _enabled_profile([])
    selected, _injected = terminology.select_glossary_for_segments(
        [src], [], profile)
    assert [entry["source"] for entry in selected] == ["#MeToo"]


def test_protection_off_adds_nothing_to_prompt():
    src = "She called it the word “serendipity.”"
    profile = models.normalize_document_profile({
        "domain": "Linguistics",
        "metalinguistic": [
            {"text": "serendipity", "kind": "quoted_term", "segment_index": 0}],
    })
    selected, injected = terminology.select_glossary_for_segments(
        [src], [], profile)
    assert selected == [] and injected == []


# ---------------------------------------------------------------------------
# QA integration: quality_tuning and core.check_translation_batch
# ---------------------------------------------------------------------------

def test_quality_rules_and_core_batch_run_metalinguistic_qa_when_enabled():
    src = "She called it the word “serendipity.”"
    tgt = "她称之为“机缘巧合”。"
    profile = _enabled_profile(["serendipity"])

    qt_findings = qt.check_quality_rules(
        src, tgt, "简体中文", 0, document_profile=profile)
    assert any(item.get("kind") == "metalinguistic_dropped"
               for item in qt_findings)

    core_findings = core.check_translation_batch(
        [src], [tgt], [], "简体中文", document_profile=profile)
    assert any(item.get("kind") == "metalinguistic_dropped"
               for item in core_findings)

    # A kept protected form is not a source-language leak.
    kept_findings = core.check_translation_batch(
        [src], ["她称之为“serendipity”（机缘巧合）。"], [], "简体中文",
        document_profile=profile)
    assert not any(item.get("kind") == "source_residue"
                   for item in kept_findings)
    assert not any(item.get("kind") == "metalinguistic_dropped"
                   for item in kept_findings)

    # Without opt-in, a kept untranslated term still gets the historical
    # source-residue finding; only the opted-in path suppresses it.
    default_findings = core.check_translation_batch(
        [src], ["她称之为“serendipity”（机缘巧合）。"], [], "简体中文")
    assert any(item.get("kind") == "source_residue"
               for item in default_findings)

    # Off by default: no metalinguistic finding.
    off_profile = models.normalize_document_profile({
        "domain": "Linguistics",
        "metalinguistic": [
            {"text": "serendipity", "kind": "quoted_term", "segment_index": 0}],
    })
    assert not any(
        item.get("kind") == "metalinguistic_dropped"
        for item in core.check_translation_batch(
            [src], [tgt], [], "简体中文", document_profile=off_profile))


def _literary_meta_profile():
    return models.normalize_document_profile({
        "domain": "文学", "genre": "长篇小说",
        "metalinguistic_protection": True,
        "metalinguistic": [
            {"text": "serendipity", "kind": "quoted_term", "segment_index": 0},
        ],
    })


def test_meta_drop_wins_over_the_same_literary_english_gloss():
    src = "She called it the word “serendipity.”"
    tgt = "她称之为“机缘巧合”（serendipitous）。"
    findings = qt.check_quality_rules(
        src, tgt, "简体中文", 0, document_profile=_literary_meta_profile())
    meta_findings = [f for f in findings if f.get("kind") == "metalinguistic_dropped"]
    gloss_findings = [f for f in findings if f.get("kind") == "literary_english_gloss"]
    assert len(meta_findings) == 1
    assert meta_findings[0]["target_span"] == "（serendipitous）"
    assert not gloss_findings


def test_kept_meta_term_does_not_suppress_an_unrelated_literary_gloss():
    src = "She called it the word “serendipity.”"
    tgt = "她称之为“serendipity”的机缘巧合（benders）。"
    findings = qt.check_quality_rules(
        src, tgt, "简体中文", 0, document_profile=_literary_meta_profile())
    assert not any(f.get("kind") == "metalinguistic_dropped" for f in findings)
    gloss = [f for f in findings if f.get("kind") == "literary_english_gloss"]
    assert len(gloss) == 1
    assert gloss[0]["target_span"] == "（benders）"


def test_a_real_extra_english_gloss_is_still_reported():
    findings = qt.check_quality_rules(
        "天气很好。", "天气很好（benders）。", "简体中文", 0,
        document_profile=_literary_meta_profile())
    assert [f.get("kind") for f in findings] == ["literary_english_gloss"]
    assert findings[0]["target_span"] == "（benders）"
