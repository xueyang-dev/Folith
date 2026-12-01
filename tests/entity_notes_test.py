"""#672 point 1 · entity / concept notes must reach the translation prompt.

The registry persists an identity note under ``notes`` (plural) and
``EntityRegistry.hints_for`` used to read only ``note`` (singular), so every
note was silently ``""``.  Worse, ``observe`` wrote the note only when it
*created* a record, so a note supplied later -- including the one
``concept_cards.record_concept_decision`` passes to ``registry.lock`` -- was
dropped for any entity that already existed.

These tests pin both halves and the end of the chain: the note must show up in
the rendered prompt the translator actually receives.
"""
from __future__ import annotations

from folith import concept_cards
from folith import context as _context
from folith.entity_registry import EntityRegistry


def _prompt_for(hints) -> str:
    """Render a minimal context packet carrying these entity hints."""
    packet = {
        "entity_hints": hints,
        "current_batch": ["The archive keeps every letter Omicron wrote."],
        "document_profile": {},
        "document_synopsis": {},
        "section_digest": {},
    }
    return _context.render_context_packet(packet)


def test_a_note_written_at_observation_reaches_hints_and_the_prompt():
    registry = EntityRegistry([])
    registry.observe("Omicron", "奥米克戎", note="the archivist, not the satellite")

    hints = registry.hints_for(["Omicron keeps the letters."])
    assert [hint["note"] for hint in hints] == ["the archivist, not the satellite"]
    assert "the archivist, not the satellite" in _prompt_for(hints)


def test_a_note_supplied_later_updates_an_existing_record():
    """The bug: only a brand-new record stored the note."""
    registry = EntityRegistry([])
    registry.observe("Omicron", "奥米克戎")
    assert registry.hints_for(["Omicron"])[0]["note"] == ""

    registry.observe("Omicron", "奥米克戎", note="the archivist",
                     provenance="reviewed")
    assert registry.hints_for(["Omicron"])[0]["note"] == "the archivist"


def test_lock_updates_the_note_on_an_existing_record():
    registry = EntityRegistry([])
    registry.observe("Omicron", "奥米克戎")
    registry.lock("Omicron", "奥米克戎", note="human decision: keep the older spelling")

    hint = registry.hints_for(["Omicron"])[0]
    assert hint["note"] == "human decision: keep the older spelling"
    assert hint["status"] == "locked"
    assert "human decision: keep the older spelling" in _prompt_for([hint])


def test_a_machine_observation_never_overwrites_a_human_note():
    registry = EntityRegistry([])
    registry.lock("Omicron", "奥米克戎", note="human note")
    registry.observe("Omicron", "奥米克戎", provenance="generated_observation",
                     note="machine guess")

    assert registry.hints_for(["Omicron"])[0]["note"] == "human note"


def test_a_concept_decision_note_reaches_the_hint():
    """``record_concept_decision`` writes its note through ``registry.lock``."""
    registry = EntityRegistry([])
    registry.observe("Omicron", "奥米克戎")
    state = {}
    concept_cards.record_concept_decision(
        state, member_keys=["Omicron"], preferred_target="奥米克戎",
        note="同一位档案管理员，不是卫星", registry=registry)

    hint = registry.hints_for(["Omicron"])[0]
    assert hint["note"] == "concept decision: 同一位档案管理员，不是卫星"
    assert "同一位档案管理员，不是卫星" in _prompt_for([hint])


def test_a_legacy_singular_note_is_still_honoured():
    """Records written before the rename stored ``note``; keep reading it."""
    registry = EntityRegistry([{"source_form": "Omicron",
                                "preferred_target": "奥米克戎",
                                "note": "legacy singular"}])
    assert registry.hints_for(["Omicron"])[0]["note"] == "legacy singular"


def test_notes_survive_a_persistence_round_trip():
    registry = EntityRegistry([])
    registry.lock("Omicron", "奥米克戎", note="survives the round trip")
    reloaded = EntityRegistry(registry.to_list())
    assert reloaded.hints_for(["Omicron"])[0]["note"] == "survives the round trip"
