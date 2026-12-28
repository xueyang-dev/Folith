"""Kept names, decades and dotted initials must not read as translation errors."""
import pytest

import core
from folith import models, review_gate, segmentation
from folith.engine.glossary_checks import check_unit_structure, find_residuals

ZH = "简体中文"


def _residue(source, target, glossary=()):
    return [(f["detected_text"], f["severity"])
            for f in core.check_translation_batch([source], [target], list(glossary), ZH)
            if f["category"] == "source_language_residue"]


def _preserve(term, **extra):
    entry = models.normalize_glossary_entry({
        "source": term, "target": term, "preferred": term,
        "behavior": "preserve", "status": "locked", "scope": "document", **extra})
    assert entry is not None
    return entry


def test_names_split_by_target_text_are_not_one_leaked_phrase():
    source = "Night Harbour followed Night Harbour, and Copper Lantern admired Night Harbour."
    target = "Night Harbour 之后还是 Night Harbour，而 Copper Lantern 很欣赏 Night Harbour。"
    assert _residue(source, target) == [
        ("Night Harbour", "informational"), ("Copper Lantern", "informational")]


@pytest.mark.parametrize("source,target,expected", [
    ("The room was sterile and quiet.", "房间显得 sterile 而安静。", "sterile"),
    ("He left behind an important piece of history.", "他留下了 important piece of history。",
     "important piece of history"),
    ("IMPORTANT NOTICE to readers", "IMPORTANT NOTICE 致读者", "IMPORTANT NOTICE"),
    ("They felt a deep ressentiment.", "他们感到很深的 ressentiment。", "ressentiment"),
])
def test_untranslated_words_are_still_actionable(source, target, expected):
    assert (expected, "actionable") in _residue(source, target)


def test_original_in_brackets_after_its_translation_is_only_a_hint():
    source = "This is mere ressentiment, nothing else."
    assert find_residuals(source, "这不过是怨恨（ressentiment），别无其他。", ZH) == [
        ("ressentiment", "informational")]
    # Brackets around a whole untranslated clause are still a leak.
    source = "He waited (because nobody answered the letters there)."
    assert find_residuals(source, "他在等（because nobody answered the letters there）。", ZH)[0][1] \
        == "actionable"


def test_address_without_scheme_is_not_a_leak():
    source = "See harbour-notes.example.co.uk/2009/05/copper-lantern.html for details."
    target = "详见 harbour-notes.example.co.uk/2009/05/copper-lantern.html。"
    assert find_residuals(source, target, ZH) == []


def test_locked_preserve_term_raises_no_residue():
    source = "Copper lantern was their first song."
    target = "copper lantern 是他们的第一首歌。"
    assert _residue(source, target) == [("copper lantern", "actionable")]
    assert _residue(source, target, [_preserve("Copper lantern")]) == []
    # The term hides itself only, not the untranslated word beside it.
    assert _residue("Copper lantern sounded sterile.", "copper lantern 听起来 sterile。",
                    [_preserve("Copper lantern")]) == [("sterile", "actionable")]


@pytest.mark.parametrize("source,target", [
    ("Clubs of the 80s and 90s.", "80、90年代的俱乐部。"),
    ("Clubs of the 80s and 90s.", "八九十年代的俱乐部。"),
    ("Films from the 60s, 70s and 80s.", "60、70和80年代的电影。"),
    ("She plays 707s and Sunlight daily.", "她每天播放《707与阳光》。"),
])
def test_decades_and_number_titles_are_not_seconds(source, target):
    assert check_unit_structure(source, target, ZH) == []


@pytest.mark.parametrize("source,target", [
    ("Wait 5 s before opening.", "打开前请等待。"),
    ("Use a 30s delay.", "使用延迟。"),
    ("Clubs of the 80s and 90s.", "80年代的俱乐部。"),
])
def test_lost_units_and_lost_decades_are_still_reported(source, target):
    assert check_unit_structure(source, target, ZH)


def test_dotted_initials_stay_in_one_sentence():
    text = "The album is by G.E.S., but nobody noticed. It came out later."
    assert [part.strip() for part in segmentation._split_sentences(text)] == [
        "The album is by G.E.S., but nobody noticed.", "It came out later."]


@pytest.mark.parametrize("source,target,routed", [
    ("There is no way out of the city.", "这座城市没有入口。", True),
    ("She was his mentor for years.", "多年来她一直是他的门徒。", True),
    ("There is no way out of the city.", "这座城市没有出口。", False),
    ("It was not loud but it was long.", "声音不大，但持续很久。", False),
])
def test_reversed_relation_is_sent_to_review_without_a_rewrite(source, target, routed):
    pair = {"source": source, "target": target}
    signals = review_gate.batch_signals_from_context(findings=[], batch_pairs=[pair])
    assert review_gate.should_run_independent_review(signals)[0] is routed
    signals = review_gate.batch_signals_from_context(
        findings=[], batch_pairs=[{**pair, "from_tm": True}])
    assert review_gate.should_run_independent_review(signals)[0] is False
