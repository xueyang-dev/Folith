"""#866: same source form as work title vs. concept/ordinary usage.

Offline only: synthetic registry records and pairs, no model calls.
"""
from __future__ import annotations

import core
from folith import consistency, terminology
from folith.entity_registry import EntityRegistry, record_usage
from folith.storage import job_repository as repo


def test_term_matches_usage_separates_work_title_from_plain_usage():
    # Historical default stays case-insensitive.
    assert terminology.term_matches("Poetry", "She wrote poetry.")
    assert terminology.term_matches("Poetry", "Poetry Quarterly published essays.")

    # Work-title usage accepts title-case variants but not the ordinary lowercase word.
    assert terminology.term_matches("Poetry", "Poetry Quarterly", usage="work_title")
    assert terminology.term_matches("Poetry", "POETRY Quarterly", usage="work_title")
    assert not terminology.term_matches("Poetry", "She wrote poetry.",
                                        usage="work_title")
    assert not terminology.term_matches("Poetry", "The poetry of the city.",
                                        usage="work_title")

    # Ordinary/concept usage excludes the work-title surface.
    assert terminology.term_matches("Poetry", "She wrote poetry.", usage="plain")
    assert not terminology.term_matches("Poetry", "Poetry Quarterly", usage="plain")

    # CJK titles are recognized when explicitly marked by title marks.
    assert terminology.term_matches("诗歌", "他读《诗歌》。", usage="work_title")
    assert not terminology.term_matches("诗歌", "他读诗歌。", usage="work_title")
    assert not terminology.term_matches("诗歌", "他读《诗歌》。", usage="plain")


def test_registry_keeps_title_and_concept_records_separate():
    registry = EntityRegistry()
    registry.observe("Poetry", "《诗歌》", segment_id=0, entity_type="book")
    registry.observe("Poetry", "诗歌", segment_id=1, entity_type="named_concept")

    assert len(registry.records) == 2
    title = registry._find("Poetry", usage="work_title")
    concept = registry._find("Poetry", usage="plain")
    assert title is not concept
    assert record_usage(title) == "work_title"
    assert record_usage(concept) == "plain"
    assert title["preferred_target"] == "《诗歌》"
    assert concept["preferred_target"] == "诗歌"

    # Persistence round-trip keeps both referent types without any new schema field.
    reloaded = EntityRegistry(registry.to_list())
    assert len(reloaded.records) == 2
    assert {record_usage(record) for record in reloaded.records} == {
        "work_title", "plain"}

    title_hints = reloaded.hints_for(["Poetry Quarterly published essays."])
    assert [(hint["source_form"], hint["preferred_target"]) for hint in title_hints] == [
        ("Poetry", "《诗歌》")]
    ordinary_hints = reloaded.hints_for(["She wrote poetry."])
    assert [(hint["source_form"], hint["preferred_target"]) for hint in ordinary_hints] == [
        ("Poetry", "诗歌")]


def test_title_preview_adds_marks_only_to_title_usage():
    registry = EntityRegistry()
    registry.observe("Poetry", "《诗歌》", segment_id=0, entity_type="book")
    record = registry._find("Poetry", usage="work_title")
    pairs = [
        {"source": "Poetry published three essays.",
         "target": "诗歌发表了三篇文章。"},
        {"source": "The poetry of the city felt heavy.",
         "target": "这座城市的诗歌显得沉重。"},
        {"source": "She wrote poetry every morning.",
         "target": "她每天清晨写诗歌。"},
    ]

    changes = consistency.preview(record, pairs, "《诗歌》")

    assert [change["index"] for change in changes] == [0]
    assert changes[0]["after"] == "《诗歌》发表了三篇文章。"
    # Concept and ordinary occurrences stay without title marks.
    assert pairs[1]["target"] == "这座城市的诗歌显得沉重。"
    assert pairs[2]["target"] == "她每天清晨写诗歌。"


def test_plain_preview_never_strips_marks_from_work_title_usage():
    registry = EntityRegistry()
    registry.observe("poetry", "诗", segment_id=1, entity_type="named_concept")
    registry.lock("poetry", "诗", entity_type="named_concept")
    record = registry._find("poetry", usage="plain")
    pairs = [
        {"source": "Poetry Quarterly published three essays.",
         "target": "《诗歌》季刊发表了三篇文章。"},
        {"source": "The poetry of the city felt heavy.",
         "target": "这座城市的诗显得沉重。"},
        {"source": "She wrote poetry every morning.",
         "target": "她每天清晨写诗。"},
    ]

    changes = consistency.preview(record, pairs, "诗歌")

    assert [change["index"] for change in changes] == [1, 2]
    assert changes[0]["after"] == "这座城市的诗歌显得沉重。"
    assert pairs[0]["target"] == "《诗歌》季刊发表了三篇文章。"


def test_lock_on_work_title_keeps_title_marks_after_stripped_repair_target():
    registry = EntityRegistry()
    registry.observe("Poetry", "《诗歌》", segment_id=0, entity_type="book")
    records = registry.to_list()
    # The repair path passes consistency.spelling(target), which strips 《》.
    registry = EntityRegistry(records)
    locked = registry.lock("Poetry", consistency.spelling("《诗歌》"),
                           entity_type="book")
    assert locked["preferred_target"] == "《诗歌》"
    assert record_usage(locked) == "work_title"


def test_entity_repair_unifies_title_and_leaves_concept_and_ordinary_alone(
        tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    try:
        pairs = [
            {"source": "Poetry published three essays.",
             "target": "诗歌发表了三篇文章。"},
            {"source": "The poetry of the city felt heavy.",
             "target": "这座城市的诗歌显得沉重。"},
            {"source": "She wrote poetry every morning.",
             "target": "她每天清晨写诗歌。"},
        ]
        registry = EntityRegistry()
        registry.observe("Poetry", "《诗歌》", segment_id=0, entity_type="book")
        state = core.new_job_state("term-usage.docx")
        state.update(
            p1_done=True, p2_done=True,
            source_lang="English", target_lang="简体中文",
            paras=[pair["source"] for pair in pairs], pairs=pairs,
            entity_registry=registry.to_list(),
        )
        core.save_job_state("usage-866", state)

        loaded = core.load_job_state("usage-866")
        preview = core.preview_entity_repair(loaded, "Poetry", "《诗歌》")
        assert [row["index"] for row in preview] == [0]
        assert preview[0]["after"] == "《诗歌》发表了三篇文章。"

        updated, indexes = core.apply_entity_repair(
            "usage-866", "Poetry", "《诗歌》", preview)
        assert indexes == [0]
        assert updated["pairs"][0]["target"] == "《诗歌》发表了三篇文章。"
        assert updated["pairs"][1]["target"] == "这座城市的诗歌显得沉重。"
        assert updated["pairs"][2]["target"] == "她每天清晨写诗歌。"
        record = EntityRegistry(updated["entity_registry"])._find(
            "Poetry", usage="work_title")
        assert record["preferred_target"] == "《诗歌》"
        assert record["status"] == "locked"
    finally:
        repo.invalidate_cache()
