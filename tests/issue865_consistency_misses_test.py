"""#865: short proper names, lowercase concepts and unrecorded occurrences.

Offline only: synthetic registry records and pairs, no model calls.
"""
from __future__ import annotations

from folith import concept_cards as cc
from folith import consistency
from folith.entity_registry import EntityRegistry


def test_short_proper_name_kept_untranslated_in_half_the_segments_is_actionable():
    registry = EntityRegistry()
    registry.observe("Amy", "艾米", segment_id=0, entity_type="person")
    registry.observe("Amy", "艾米", segment_id=1, entity_type="person")
    pairs = [
        {"source": "Amy came home.", "target": "艾米回家了。"},
        {"source": "Amy called.", "target": "艾米打了电话。"},
        {"source": "Amy left.", "target": "Amy离开了。"},
        {"source": "Amy slept.", "target": "Amy睡着了。"},
    ]

    findings = consistency.findings(registry.to_list(), pairs)

    assert [(f["source"], f["severity"]) for f in findings] == [
        ("Amy", "actionable")]
    finding = findings[0]
    assert finding["type"] == "entity_conflict"
    assert finding["segment_indexes"] == [0, 1, 2, 3]
    kept = [row for row in finding["occurrences"] if "Amy" in row["variants"]]
    assert [row["index"] for row in kept] == [2, 3]


def test_lowercase_concept_with_three_translations_is_actionable():
    registry = EntityRegistry()
    registry.observe("whiteness", "白性", segment_id=0)
    registry.observe("whiteness", "白色性", segment_id=1)
    registry.observe("whiteness", "白度", segment_id=2)
    pairs = [
        {"source": "Whiteness filled the room.", "target": "白性充满了房间。"},
        {"source": "The whiteness of the page.", "target": "书页的白色性。"},
        {"source": "Whiteness returned.", "target": "白度再次出现。"},
    ]

    findings = consistency.findings(registry.to_list(), pairs)

    assert len(findings) == 1
    finding = findings[0]
    assert finding["source"] == "whiteness"
    assert finding["severity"] == "actionable"
    assert finding["observed_targets"] == sorted(["白性", "白色性", "白度"])


def test_lowercase_common_noun_with_one_variant_is_still_not_reported():
    registry = EntityRegistry()
    registry.observe("the bear", "熊", segment_id=0)
    registry.observe("the bear", "那头熊", segment_id=1)
    pairs = [
        {"source": "The bear slept.", "target": "熊睡着了。"},
        {"source": "Then the bear woke.", "target": "然后那头熊醒了。"},
    ]

    assert consistency.findings(registry.to_list(), pairs) == []


def test_human_confirmed_lowercase_concept_is_not_skipped_as_common_noun():
    registry = EntityRegistry()
    registry.observe("whiteness", "白色性", segment_id=0)
    pairs = [
        {"source": "Whiteness filled the room.", "target": "白色性充满了房间。"},
    ]
    state = {}
    cc.record_concept_decision(state, member_keys=["whiteness"],
                               preferred_target="白性")

    findings = consistency.findings(registry.to_list(), pairs, state)

    assert len(findings) == 1
    assert findings[0]["source"] == "whiteness"
    assert findings[0]["severity"] == "actionable"
    assert findings[0]["inherited_preferred"] == "白性"
    assert findings[0]["segment_indexes"] == [0]


def test_current_occurrences_scans_all_source_matching_segments():
    registry = EntityRegistry()
    registry.observe("Stark", "斯塔克", segment_id=0)
    # This target is known in the registry but was never recorded as occurring
    # in a segment; only the full source-match scan can find it.
    registry.observe("Stark", "施塔克", segment_id=None)
    record = registry._find("Stark")
    pairs = [
        {"source": "Stark spoke.", "target": "斯塔克说话。"},
        {"source": "Stark returned.", "target": "施塔克回来了。"},
    ]

    rows = consistency.current_occurrences(record, pairs)
    findings = consistency.findings(registry.to_list(), pairs)

    assert [row["index"] for row in rows] == [0, 1]
    assert [finding["source"] for finding in findings] == ["Stark"]
    assert findings[0]["severity"] == "actionable"
    assert findings[0]["segment_indexes"] == [0, 1]


def test_rejected_entity_is_not_reported_for_kept_source_form():
    registry = EntityRegistry()
    registry.observe("Amy", "艾米", segment_id=0, entity_type="person")
    record = registry._find("Amy")
    record["status"] = "rejected"
    record["occurrences"] = [0, 1]
    pairs = [
        {"source": "Amy came home.", "target": "艾米回家了。"},
        {"source": "Amy left.", "target": "Amy离开了。"},
    ]

    assert consistency.findings(registry.to_list(), pairs) == []


def test_preview_and_change_snippets_fall_back_without_recorded_occurrences():
    registry = EntityRegistry()
    registry.observe("Crown", "皇冠", segment_id=None, entity_type="organization")
    record = registry._find("Crown")
    assert record["occurrences"] == []
    assert record["first_seen_segment"] is None
    assert all(item.get("segment_id") is None
               for item in record.get("observations") or [])
    pairs = [{"source": "Crown published it.",
              "target": "皇冠出版了它。"}]

    rows = consistency.current_occurrences(record, pairs, full_scan=False)
    changes = consistency.preview(record, pairs, "皇冠出版社")
    snippets = consistency.change_snippets(record, pairs, "皇冠出版社")

    assert [row["index"] for row in rows] == [0]
    assert [change["index"] for change in changes] == [0]
    assert changes[0]["after"] == "皇冠出版社出版了它。"
    assert [item["segment_index"] for item in snippets] == [0]


def test_parenthetical_after_chinese_is_not_a_conflict():
    registry = EntityRegistry()
    registry.observe("Amy", "艾米", segment_id=0, entity_type="person")
    pairs = [
        {"source": "Amy came home.", "target": "艾米回家了。"},
        {"source": "Amy called.", "target": "艾米（Amy）打了电话。"},
        {"source": "Amy left.", "target": "艾米 (Amy) 离开了。"},
    ]

    assert consistency.findings(registry.to_list(), pairs) == []

    concept = EntityRegistry()
    concept.observe("whiteness", "白色性", segment_id=0)
    pages = [{"source": "Whiteness fills the page.",
              "target": "书页的白色性（whiteness）。"}]
    assert consistency.findings(concept.to_list(), pages) == []


def test_parenthetical_not_after_chinese_still_counts_source_form():
    registry = EntityRegistry()
    registry.observe("Amy", "艾米", segment_id=0, entity_type="person")
    pairs = [{"source": "Amy came home.",
              "target": "（Amy）艾米回家了。"}]

    findings = consistency.findings(registry.to_list(), pairs)

    assert [finding["source"] for finding in findings] == ["Amy"]


def test_known_proper_name_kept_source_when_translation_exists_elsewhere_is_actionable():
    registry = EntityRegistry()
    registry.observe("Amy", "艾米", segment_id=None, entity_type="person")
    pairs = [
        {"source": "Amy came home.", "target": "Amy came home."},
        {"source": "Amy left.", "target": "Amy left."},
    ]

    findings = consistency.findings(registry.to_list(), pairs)

    assert [(f["source"], f["severity"]) for f in findings] == [
        ("Amy", "actionable")]
    finding = findings[0]
    assert finding["type"] == "entity_conflict"
    assert finding["segment_indexes"] == [0, 1]
    assert all(any(value.casefold() == "amy" for value in row["variants"])
               for row in finding["occurrences"])


def test_human_accepted_lowercase_concept_with_one_divergent_variant_is_actionable():
    registry = EntityRegistry()
    registry.observe("whiteness", "白性", segment_id=0)
    registry.observe("whiteness", "白色性", segment_id=1)
    registry.accept("whiteness", "白性")
    pairs = [
        {"source": "Whiteness filled the room.", "target": "白色性充满了房间。"},
    ]

    findings = consistency.findings(registry.to_list(), pairs)

    assert [(f["source"], f["severity"]) for f in findings] == [
        ("whiteness", "actionable")]
    assert findings[0]["observed_targets"] == ["白色性"]


def test_human_accepted_concept_accepting_all_variants_is_not_reported():
    registry = EntityRegistry()
    registry.observe("whiteness", "白性", segment_id=0)
    registry.observe("whiteness", "白色性", segment_id=1)
    record = registry.accept("whiteness", "白性")
    record["accepted_variants"] = ["白性", "白色性"]
    pairs = [
        {"source": "Whiteness filled the room.", "target": "白色性充满了房间。"},
        {"source": "Whiteness returned.", "target": "白性再次出现。"},
    ]

    assert consistency.findings(registry.to_list(), pairs) == []


def test_ordinary_lowercase_noun_kept_source_is_still_not_reported():
    registry = EntityRegistry()
    registry.observe("the bear", "熊", segment_id=0)
    pairs = [
        {"source": "The bear slept.", "target": "the bear slept."},
    ]

    assert consistency.findings(registry.to_list(), pairs) == []


def test_preserve_behavior_keeps_source_without_conflict():
    registry = EntityRegistry()
    registry.observe("Amy", "艾米", segment_id=None, entity_type="person",
                     behavior="preserve")
    pairs = [{"source": "Amy came home.", "target": "Amy came home."}]

    assert consistency.findings(registry.to_list(), pairs) == []


def test_proper_name_kept_source_without_any_known_translation_is_not_reported():
    registry = EntityRegistry()
    registry.observe("Amy", "Amy", segment_id=None, entity_type="person")
    pairs = [{"source": "Amy came home.", "target": "Amy came home."}]

    assert consistency.findings(registry.to_list(), pairs) == []


def test_human_accepted_lowercase_concept_keeping_source_is_actionable():
    registry = EntityRegistry()
    registry.accept("whiteness", "白性")
    pairs = [{"source": "Whiteness filled the room.",
              "target": "Whiteness filled the room."}]

    findings = consistency.findings(registry.to_list(), pairs)

    assert [(f["source"], f["severity"]) for f in findings] == [
        ("whiteness", "actionable")]
