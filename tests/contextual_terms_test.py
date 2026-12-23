"""092-A4 (#976): pure contextual-variant matcher."""
from __future__ import annotations

import copy
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from folith import contextual_terms  # noqa: E402


def _decision(*variants):
    return {"contextual_variants": list(variants)}


def test_match_single_variant_and_no_match():
    decision = _decision(
        {"target": "银行", "context_cues": ["bank"]},
        {"target": "河岸", "context_cues": ["river"]},
    )
    matched = contextual_terms.match(decision, "The bank is closed.")
    assert matched == {
        "status": "matched", "variant": "银行", "cues": ["bank"]}
    none = contextual_terms.match(decision, "Nothing relevant here.")
    assert none == {"status": "none", "variant": None, "cues": []}


def test_match_rejects_empty_cue_lists_and_blank_cues():
    assert contextual_terms.match({}, "any text") == {
        "status": "none", "variant": None, "cues": []}
    decision = _decision(
        {"target": "空线索", "context_cues": []},
        {"target": "空白线索", "context_cues": ["", "   ", None, 3]},
        {"target": "无字段"},
    )
    for source in ("", "any text", "   "):
        assert contextual_terms.match(decision, source) == {
            "status": "none", "variant": None, "cues": []}


def test_match_case_insensitivity_word_boundary_and_inflection():
    decision = _decision(
        {"target": "银行", "context_cues": ["bank"]},
        {"target": "工具", "context_cues": ["AI"]},
    )
    assert contextual_terms.match(
        decision, "the BANK opens today")["variant"] == "银行"
    assert contextual_terms.match(
        decision, "The banks were full.")["variant"] == "银行"
    assert contextual_terms.match(
        decision, "The banking sector grew.")["variant"] == "银行"
    assert contextual_terms.match(
        decision, "The banked fire glowed.")["variant"] == "银行"
    assert contextual_terms.match(
        decision, "The embankment was empty.")["status"] == "none"
    assert contextual_terms.match(
        decision, "The MAIN mountain range.")["status"] == "none"
    assert contextual_terms.match(
        decision, "The AI model works.")["variant"] == "工具"


def test_match_cjk_and_arabic_cues():
    decision = _decision(
        {"target": "银行", "context_cues": ["银行"]},
        {"target": "房屋", "context_cues": ["بيت"]},
    )
    assert contextual_terms.match(
        decision, "河岸边的银行很大。")["variant"] == "银行"
    assert contextual_terms.match(
        decision, "هذا بيت كبير")["variant"] == "房屋"
    assert contextual_terms.match(
        decision, "河岸边的商店很大。")["status"] == "none"


def test_match_longer_cue_covers_contained_shorter_cue():
    decision = _decision(
        {"target": "银行", "context_cues": ["bank"]},
        {"target": "河岸", "context_cues": ["river bank"]},
    )
    covered = contextual_terms.match(decision, "He sat by the river bank.")
    assert covered == {
        "status": "matched", "variant": "河岸", "cues": ["river bank"]}

    same_target = _decision(
        {"target": "河岸", "context_cues": ["bank", "river bank"]},
    )
    assert contextual_terms.match(
        same_target, "He sat by the river bank.") == {
        "status": "matched", "variant": "河岸", "cues": ["river bank"]}

    # The shorter cue still matches outside the longer cue's span.
    two_places = contextual_terms.match(
        decision, "The bank closed; later he sat by the river bank.")
    assert two_places["status"] == "multiple"
    assert two_places["variant"] is None
    assert set(two_places["cues"]) == {"bank", "river bank"}


def test_match_two_contexts_in_same_segment_is_multiple():
    decision = _decision(
        {"target": "银行", "context_cues": ["bank"]},
        {"target": "项目", "context_cues": ["project"]},
    )
    result = contextual_terms.match(decision, "The bank approved the project.")
    assert result["status"] == "multiple"
    assert result["variant"] is None
    assert result["cues"] == ["bank", "project"]


def test_match_same_target_with_multiple_non_nested_cues_stays_matched():
    decision = _decision(
        {"target": "河岸", "context_cues": ["river", "bank"]},
    )
    result = contextual_terms.match(decision, "The river bank is quiet.")
    assert result == {
        "status": "matched", "variant": "河岸", "cues": ["river", "bank"]}


def test_match_is_pure_and_does_not_mutate_decision():
    decision = _decision(
        {"target": "银行", "context_cues": ["bank"]},
        {"target": "河岸", "context_cues": ["river bank"]},
    )
    before = copy.deepcopy(decision)
    first = contextual_terms.match(decision, "river bank")
    second = contextual_terms.match(decision, "river bank")
    assert first == second
    assert decision == before


def test_match_ten_thousand_segments_by_fifty_concepts_reports_timing():
    concepts = [
        _decision(
            {"target": f"甲{i}", "context_cues": [f"alpha{i}", f"bank{i}"]},
            {"target": f"乙{i}", "context_cues": [f"beta{i}", f"project{i}"]},
        )
        for i in range(50)
    ]
    segments = [
        f"segment {j} alpha{j % 50} bank{j % 50} plain text"
        for j in range(10000)
    ]
    matched = 0
    start = time.perf_counter()
    for segment in segments:
        for decision in concepts:
            if contextual_terms.match(decision, segment)["status"] != "none":
                matched += 1
    elapsed = time.perf_counter() - start
    assert matched == 10000
    assert elapsed < 30.0, f"10,000 x 50 match took {elapsed:.2f}s"
    print(f"10,000 segments x 50 concepts: {elapsed:.3f}s")
