"""#864: generated_continuity rank, source-form rejection, frequency and humans."""
from __future__ import annotations

import random

import core
from folith import entity_registry, knowledge
from folith.entity_registry import (
    PROVENANCE_RANK,
    STATUS_BY_PROVENANCE,
    EntityRegistry,
)


def test_generated_continuity_has_an_explicit_rank_and_status():
    assert PROVENANCE_RANK["generated_continuity"] > 0
    assert STATUS_BY_PROVENANCE["generated_continuity"] == "observed"
    # Both channels are unverified machine observations: same tier, below
    # reviewed/human decisions.
    assert PROVENANCE_RANK["generated_continuity"] == \
        PROVENANCE_RANK["generated_observation"]
    assert PROVENANCE_RANK["generated_continuity"] < PROVENANCE_RANK["tm_approved"]
    assert PROVENANCE_RANK["generated_continuity"] < PROVENANCE_RANK["reviewed"]
    assert PROVENANCE_RANK["human_accepted"] > PROVENANCE_RANK["generated_continuity"]
    assert PROVENANCE_RANK["human_locked"] > PROVENANCE_RANK["human_accepted"]


def test_source_form_first_then_many_translations_prefers_translation():
    registry = EntityRegistry()
    registry.observe(
        "Lydia", "Lydia", segment_id=0, provenance="generated_continuity")
    record = registry.records[0]
    assert record["preferred_target"] != "Lydia"
    for index in range(1, 5):
        registry.observe(
            "Lydia", "莉迪亚", segment_id=index,
            provenance="generated_continuity")
    record = registry.records[0]
    assert record["preferred_target"] == "莉迪亚"
    assert record["provenance"] == "generated_continuity"
    assert record["status"] == "observed"
    assert registry.hints_for(["Lydia"])[0]["preferred_target"] == "莉迪亚"


def test_source_form_equivalence_ignores_case_and_punctuation():
    registry = EntityRegistry()
    registry.observe(
        "The Repellent Fence", "the repellent-fence!", segment_id=0,
        entity_type="artwork", provenance="generated_continuity")
    assert registry.records[0]["preferred_target"] == ""


def test_legacy_source_like_preferred_is_replaced_by_translated_observation():
    legacy = [{
        "id": "entity-0001",
        "source_form": "Lydia",
        "preferred_target": "Lydia",
        "observed_target": "Lydia",
        "entity_type": "person",
        "provenance": "generated_continuity",
        "status": "observed",
        "observations": [
            {"target": "Lydia", "segment_id": 0,
             "provenance": "generated_continuity"},
        ],
    }]
    registry = EntityRegistry(legacy)
    assert registry.records[0]["preferred_target"] == ""
    registry.observe(
        "Lydia", "莉迪亚", segment_id=1, provenance="generated_continuity")
    assert registry.records[0]["preferred_target"] == "莉迪亚"


def test_legacy_observations_with_translation_replace_source_preferred_on_load():
    legacy = [{
        "source_form": "Lydia",
        "preferred_target": "Lydia",
        "entity_type": "person",
        "provenance": "generated_continuity",
        "observations": [
            {"target": "Lydia", "segment_id": 0,
             "provenance": "generated_continuity"},
            {"target": "莉迪亚", "segment_id": 1,
             "provenance": "generated_continuity"},
        ],
    }]
    registry = EntityRegistry(legacy)
    assert registry.records[0]["preferred_target"] == "莉迪亚"


def test_same_rank_conflict_picks_highest_count_and_keeps_conflicts():
    registry = EntityRegistry()
    registry.observe(
        "Kafka", "卡夫卡", segment_id=0, provenance="generated_continuity")
    for index in (1, 2, 3):
        registry.observe(
            "Kafka", "卡夫卡", segment_id=index,
            provenance="generated_continuity")
    for index in (4, 5):
        registry.observe(
            "Kafka", "卡夫卡K", segment_id=index,
            provenance="generated_continuity")
    record = registry.records[0]
    assert record["preferred_target"] == "卡夫卡"
    assert record["conflicts"]
    assert any(item["observed_target"] == "卡夫卡K"
               for item in record["conflicts"])


def test_same_rank_tie_is_deterministic_and_commit_order_independent():
    observations = [
        ("Lydia", "莉迪亚", 0), ("Lydia", "莉迪娅", 1),
        ("Lydia", "莉迪亚", 3), ("Lydia", "莉迪娅", 4),
    ]
    expected = None
    for seed in range(8):
        shuffled = list(observations)
        random.Random(seed).shuffle(shuffled)
        registry = EntityRegistry()
        for source, target, segment in shuffled:
            registry.observe(
                source, target, segment_id=segment,
                provenance="generated_continuity")
        target = registry.records[0]["preferred_target"]
        if expected is None:
            expected = target
        assert target == expected == "莉迪亚"


def test_human_lock_and_accept_are_never_changed_by_observations():
    for method, provenance, status, confidence in (
        ("lock", "human_locked", "locked", 1.0),
        ("accept", "human_accepted", "human_accepted", 0.95),
    ):
        registry = EntityRegistry()
        getattr(registry, method)("Lydia", "莉迪亚", entity_type="person")
        for index in range(10):
            registry.observe(
                "Lydia", f"莉迪娅{index}", segment_id=index,
                provenance="generated_continuity", confidence=0.35)
        registry.observe(
            "Lydia", "Lydia", segment_id=99,
            provenance="generated_continuity")
        record = registry.records[0]
        assert record["preferred_target"] == "莉迪亚"
        assert record["provenance"] == provenance
        assert record["status"] == status
        assert record["confidence"] == confidence


def test_same_rank_same_segment_tie_breaks_by_casefold_then_raw_spelling():
    registry = EntityRegistry()
    registry.observe(
        "Lydia", "Zeta", segment_id=0, provenance="generated_continuity")
    registry.observe(
        "Lydia", "alpha", segment_id=0, provenance="generated_continuity")
    assert registry.records[0]["preferred_target"] == "alpha"

    registry = EntityRegistry()
    registry.observe(
        "Lydia", "zeta", segment_id=0, provenance="generated_continuity")
    registry.observe(
        "Lydia", "Zeta", segment_id=0, provenance="generated_continuity")
    assert registry.records[0]["preferred_target"] == "Zeta"


def test_higher_provenance_rank_outranks_higher_frequency():
    registry = EntityRegistry()
    for index in range(4):
        registry.observe(
            "Kafka", "卡夫克", segment_id=index,
            provenance="generated_continuity")
    registry.observe(
        "Kafka", "卡夫卡", segment_id=4, provenance="tm_approved")
    record = registry.records[0]
    assert record["preferred_target"] == "卡夫卡"
    assert record["provenance"] == "tm_approved"


def test_preserve_behavior_keeps_the_source_form():
    registry = EntityRegistry()
    registry.observe(
        "ACME", "ACME", segment_id=0,
        provenance="generated_continuity", behavior="preserve")
    assert registry.records[0]["behavior"] == "preserve"
    assert registry.records[0]["preferred_target"] == "ACME"
    registry.observe(
        "ACME", "ACME", segment_id=1,
        provenance="generated_continuity", behavior="preserve")
    assert registry.records[0]["preferred_target"] == "ACME"
    # Older serialized records carrying behavior read back with the same rule.
    loaded = EntityRegistry([{
        "source_form": "ACME", "preferred_target": "ACME",
        "behavior": "preserve", "provenance": "generated_continuity",
        "status": "observed",
    }])
    assert loaded.records[0]["preferred_target"] == "ACME"


def test_glossary_preserve_behavior_reaches_entity_observation_event():
    extraction = knowledge.BatchExtraction(
        valid_sources=["ACME sells."], valid_targets=["ACME 有售。"],
        valid_segment_ids=[0],
        observations=[{"source_expression": "ACME",
                       "observed_target": "ACME",
                       "kind": "organization", "segment_id": 0}])
    glossary = [{"source": "ACME", "behavior": "preserve"}]
    _candidates, events, _ = knowledge.merge_extraction(
        extraction, ["ACME sells."], [], glossary)
    event = next(item for item in events
                 if item["type"] == "entity_observation")
    assert event["behavior"] == "preserve"


def test_glossary_preserve_behavior_matches_source_aliases():
    extraction = knowledge.BatchExtraction(
        valid_sources=["Acme Corp sells."], valid_targets=["Acme Corp 有售。"],
        valid_segment_ids=[0],
        observations=[{"source_expression": "Acme Corp",
                       "observed_target": "Acme Corp",
                       "kind": "organization", "segment_id": 0}])
    glossary = [{"source": "ACME", "source_aliases": ["Acme Corp"],
                 "behavior": "preserve"}]
    _candidates, events, _ = knowledge.merge_extraction(
        extraction, ["Acme Corp sells."], [], glossary)
    event = next(item for item in events
                 if item["type"] == "entity_observation")
    assert event["behavior"] == "preserve"
    registry = EntityRegistry()
    registry.observe(
        event["source"], event["observed_target"],
        entity_type=event["kind"], segment_id=event["segment_id"],
        provenance=event["provenance"], confidence=event["confidence"],
        behavior=event["behavior"])
    assert registry.records[0]["preferred_target"] == "Acme Corp"
    legacy = [{"source": "ACME", "aliases": ["Acme Corp"],
               "behavior": "preserve"}]
    _candidates, events, _ = knowledge.merge_extraction(
        extraction, ["Acme Corp sells."], [], legacy)
    event = next(item for item in events
                 if item["type"] == "entity_observation")
    assert event["behavior"] == "preserve"


def test_old_state_file_remains_readable_and_is_repaired_on_load(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("legacy864.docx")
    state["entity_registry"] = [{
        "id": "entity-0001",
        "source_form": "Lydia",
        "preferred_target": "Lydia",
        "entity_type": "person",
        "provenance": "generated_continuity",
        "status": "observed",
        "observations": [
            {"target": "Lydia", "segment_id": 0},
            {"target": "莉迪亚", "segment_id": 1,
             "provenance": "generated_continuity"},
        ],
    }]
    core.save_job_state("legacy8640000001", state)
    loaded = core.load_job_state("legacy8640000001")
    record = loaded["entity_registry"][0]
    assert record["source_form"] == "Lydia"
    assert record["preferred_target"] == "莉迪亚"
    assert record["behavior"] == "translate"
    assert entity_registry.normalize_registry(loaded["entity_registry"])[0][
        "preferred_target"] == "莉迪亚"
