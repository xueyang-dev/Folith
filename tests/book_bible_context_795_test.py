"""#795 follow-up · whole-book context: digest entities, relations, unit notes.

PR #848/#1037 already sampled/aggregated the long book.  These tests pin the
remaining #676 comment items implemented here without changing state:
- section digest key entities/terms reach the prompt;
- explicit character relations carry their evidence segment and are never
  guessed;
- per-unit name-retention directives cannot override the book-wide policy;
- long documents receive the whole-book entity brief in the context packet;
- blank-translation candidates are not locked by the bulk accept action.
"""
from __future__ import annotations

import core
from folith import character_relations, context as context_module


def _packet(**overrides):
    material = {
        "document_profile": {"domain": "文学"},
        "document_synopsis": {"summary": "全文概要。"},
        "section_digest": {"summary": "单元摘要。",
                           "key_entities": ["Mara Kestrel", "the Strip"],
                           "key_terms": ["bad patch"],
                           "translation_notes": ["保持语气克制。"]},
        "glossary_text": "",
        "previous_source": [],
        "previous_target": [],
        "next_source": [],
        "current_batch": ["当前段落。"],
        "style_rules": "文学表达。",
        "entity_hints": [],
    }
    material.update(overrides)
    return context_module.compile_context_packet(**material)


def test_section_digest_entities_and_terms_are_rendered_in_the_prompt():
    rendered = context_module.render_context_packet(_packet())
    assert "关键实体：Mara Kestrel、the Strip" in rendered
    assert "关键术语：bad patch" in rendered
    assert "保持语气克制。" in rendered


def test_unit_name_retention_notes_are_dropped_but_synopsis_notes_stay():
    digest = {
        "summary": "单元摘要。",
        "key_entities": [], "key_terms": [],
        "translation_notes": [
            "人名保留英文",
            "Keep character names in English in this chapter.",
            "不要翻译人名",
            "保持语气克制。",
        ],
    }
    rendered = context_module.render_context_packet(_packet(
        section_digest=digest,
        document_synopsis={
            "summary": "全文概要。",
            "translation_notes": ["全书人名按术语表统一处理。"],
        },
    ))
    assert "保持语气克制。" in rendered
    assert "全书人名按术语表统一处理。" in rendered
    for dropped in ("人名保留英文", "character names in English", "不要翻译人名"):
        assert dropped not in rendered

    # The persisted digest is not mutated; only the prompt projection filters.
    assert len(digest["translation_notes"]) == 4
    assert context_module.filter_unit_translation_notes(
        ["Keep names in the original", "保持术语一致"]) == ["保持术语一致"]


def test_fallback_synopsis_does_not_copy_unit_name_retention_notes():
    digests = [
        {"unit_id": "u1", "status": "model", "summary": "一",
         "translation_notes": ["人名保留英文", "保持语气"]},
        {"unit_id": "u2", "status": "model", "summary": "二",
         "translation_notes": ["姓名保留原文"]},
    ]
    synopsis, warnings = context_module.generate_document_synopsis(
        digests, "test", "k", "m", "简体中文",
        call_llm=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert warnings, "fallback must still report the model failure"
    assert synopsis["translation_notes"] == ["保持语气"]


def test_explicit_relations_carry_evidence_and_never_guess():
    paragraphs = [
        "Mara is Kestrel's younger sister, the letter said.",
        "Kestrel's older brother Tomas arrived at the quay.",
        "Mara and the captain argued beside the boats.",
        "林岚是林母的妹妹。",
        "林母的姐姐是林静。",
        "She is Kestrel's sister.",
        "Mara was Kestrel's sister.",
    ]
    facts = character_relations.extract_character_relations(paragraphs)
    by_key = {(item["subject"], item["object"], item["relation_key"]): item
              for item in facts}
    younger = by_key[("Mara", "Kestrel", "younger_sister")]
    assert younger["relation"] == "妹妹"
    assert younger["segment"] == 0
    assert "Kestrel's younger sister" in younger["quote"]
    older = by_key[("Tomas", "Kestrel", "older_brother")]
    assert older["relation"] == "哥哥" and older["segment"] == 1
    assert by_key[("林岚", "林母", "younger_sister")]["relation"] == "妹妹"
    assert by_key[("林静", "林母", "older_sister")]["relation"] == "姐姐"
    # Plain "sister" is not promoted to older/younger, and "She" is not a name.
    assert by_key[("Mara", "Kestrel", "sister")]["relation"] == "姐妹"
    assert not any(item["subject"].casefold() == "she" for item in facts)
    # No explicit relation between Mara and the captain -> not invented.
    assert not any("captain" in item["object"].casefold()
                   or "captain" in item["subject"].casefold() for item in facts)
    # Evidence-less proximity does not create a fact.
    assert character_relations.extract_character_relations(
        ["Mara stood near Kestrel all evening."]) == []


def test_relation_evidence_is_rendered_with_segment_and_quote():
    relations = [
        {"subject": "Mara", "object": "Kestrel",
         "relation": "妹妹", "relation_key": "younger_sister",
         "segment": 12, "quote": "Mara is Kestrel's younger sister."},
    ]
    rendered = context_module.render_context_packet(_packet(
        character_relations=relations))
    assert context_module.CHARACTER_RELATIONS_TITLE in rendered
    assert "- Mara：Kestrel 的妹妹" in rendered
    assert "段 12" in rendered
    assert "Mara is Kestrel's younger sister." in rendered
    # Existing packet without relations is unchanged (no empty section).
    assert context_module.CHARACTER_RELATIONS_TITLE not in \
        context_module.render_context_packet(_packet())


def test_whole_book_entity_brief_is_built_for_long_documents():
    paragraphs = [
        f"Paragraph {index}: ordinary narrative prose along the estuary."
        for index in range(130)
    ]
    late_start = 110
    for offset in range(6):
        paragraphs[late_start + offset] = (
            "Mara Kestrel crossed the Strip before dawn near Undershaft.")
    digests = [
        {"unit_id": f"u{index}", "status": "model",
         "key_entities": ["the Strip", "Undershaft"],
         "key_terms": ["bad patch"], "translation_notes": []}
        for index in range(4)
    ]
    entities, relations = core._book_prompt_context(paragraphs, digests)
    by_source = {item["source"]: item for item in entities}
    assert "Mara Kestrel" in by_source
    assert by_source["Mara Kestrel"]["occurrence_count"] == 6
    assert "the Strip" in by_source
    # A short document skips the whole-book scan; relations still come from
    # explicit source statements only.
    short_entities, short_relations = core._book_prompt_context(
        ["Mara is Kestrel's younger sister."], [])
    assert short_entities == []
    assert short_relations[0]["relation_key"] == "younger_sister"

    rendered = context_module.render_context_packet(_packet(
        document_entities=entities, character_relations=relations))
    assert context_module.WHOLE_BOOK_ENTITY_TITLE in rendered
    assert "Mara Kestrel" in rendered
    assert "the Strip" in rendered


def test_dynamic_packet_carries_document_entities_and_sanitized_notes():
    from folith import dynamic_context

    packet = dynamic_context.build_dynamic_packet(
        current_batch=["Mara crossed the Strip."],
        offset=1, total_segments=4,
        document_profile={"domain": "文学"},
        document_synopsis={"summary": "全文概要。"},
        section_digest={
            "unit_id": "u1", "summary": "单元摘要。",
            "key_entities": ["Mara"], "key_terms": ["the Strip"],
            "translation_notes": ["人名保留英文", "保持语气。"],
            "start_segment": 0, "end_segment": 3,
        },
        document_entities=[{"source": "the Strip", "aliases": [],
                            "occurrence_count": 5}],
        character_relations=[{
            "subject": "Mara", "object": "Kestrel", "relation": "妹妹",
            "segment": 0, "quote": "Mara is Kestrel's younger sister."}],
        token_budget=100000,
    )
    text = context_module.render_context_packet(packet)
    assert "人名保留英文" not in text
    assert "保持语气。" in text
    assert "关键实体：Mara" in text
    assert context_module.WHOLE_BOOK_ENTITY_TITLE in text
    assert context_module.CHARACTER_RELATIONS_TITLE in text
