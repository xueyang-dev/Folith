"""OC-284 / #944 §1: occurrence identity, recall and evidence validation."""
from __future__ import annotations

from folith.book_bible_occurrences import (
    DisambiguationProposal,
    Entity,
    Occurrence,
    apply_disambiguation,
    disambiguate_occurrences,
    recall_occurrences,
    revalidate_occurrences,
)


def test_same_segment_two_meanings_are_recalled_and_judged_independently():
    segment = "Poetry published a new poem about poetry."
    segments = {"seg-1": segment}
    entities = [
        Entity(id="magazine-poetry", entity_type="book", aliases=("Poetry",)),
        Entity(id="concept-poetry", entity_type="concept", aliases=("poetry",)),
    ]

    occurrences = recall_occurrences(segments, entities)
    assert len(occurrences) == 2
    first, second = occurrences
    assert first.surface == "Poetry" and first.span == (0, 6)
    assert second.surface == "poetry"
    assert second.span == (segment.rindex("poetry"),
                           segment.rindex("poetry") + len("poetry"))
    # Same form recalls both entities; case is only a recall/usage hint, not
    # an identity decision.  Both spans start as pending review.
    assert set(first.candidate_ids) == {"magazine-poetry", "concept-poetry"}
    assert set(second.candidate_ids) == {"magazine-poetry", "concept-poetry"}
    assert first.usage == "work_title" and second.usage == "plain"
    assert first.status == second.status == "needs_review"
    assert first.evidence and first.evidence[0]["quote"] == "Poetry"
    assert second.evidence[0]["quote"] == "poetry"

    result = apply_disambiguation(
        occurrences, entities,
        [
            {
                "segment_uid": "seg-1", "start": first.start, "end": first.end,
                "entity_id": "magazine-poetry", "quote": "Poetry",
                "usage": "work_title", "confirmed": True,
            },
            {
                "segment_uid": "seg-1", "start": second.start, "end": second.end,
                "entity_id": "concept-poetry", "quote": "poetry",
                "usage": "plain",
            },
        ],
        segments,
    )
    assert result.accepted_count == 2 and not result.rejected
    by_span = {item.span: item for item in result.occurrences}
    confirmed = by_span[first.span]
    proposed = by_span[second.span]
    assert confirmed.entity_id == "magazine-poetry"
    assert confirmed.status == "confirmed"
    assert confirmed.usage == "work_title"
    assert proposed.entity_id == "concept-poetry"
    assert proposed.status == "proposed"
    assert proposed.usage == "plain"
    # Evidence keeps the surface match and appends the validated decision.
    assert [item["kind"] for item in confirmed.evidence] == [
        "surface_match", "disambiguation"]


def test_same_surname_different_people_short_names_only_recall():
    segment = "Lin Wei met Lin Chen. Lin smiled."
    segments = {"seg-1": segment}
    entities = [
        Entity(id="person-lin-wei", entity_type="person",
               aliases=("Lin Wei", "Lin")),
        Entity(id="person-lin-chen", entity_type="person",
               aliases=("Lin Chen", "Lin")),
    ]

    occurrences = recall_occurrences(segments, entities)
    assert [item.surface for item in occurrences] == ["Lin Wei", "Lin Chen", "Lin"]
    full_wei, full_chen, short = occurrences
    assert full_wei.candidate_ids == ("person-lin-wei",)
    assert full_chen.candidate_ids == ("person-lin-chen",)
    assert set(short.candidate_ids) == {"person-lin-wei", "person-lin-chen"}
    # Even an unambiguous full name is still recall (proposed), never
    # confirmed without an actual decision.
    assert full_wei.status == full_chen.status == "proposed"
    assert short.status == "needs_review"

    result = apply_disambiguation(
        occurrences, entities,
        [
            {"occurrence_index": 0, "entity_id": "person-lin-wei",
             "quote": "Lin Wei"},
            {"occurrence_index": 2, "entity_id": "person-lin-chen",
             "quote": "Lin", "confirmed": True},
        ],
        segments,
    )
    assert result.accepted_count == 2 and not result.rejected
    assert result.occurrences[0].entity_id == "person-lin-wei"
    assert result.occurrences[0].status == "proposed"
    assert result.occurrences[2].entity_id == "person-lin-chen"
    assert result.occurrences[2].status == "confirmed"


def test_known_long_compound_protects_shorter_term_inside_it():
    segments = {"seg-1": "大模型和模型都在这里。"}
    model = Entity(id="model", entity_type="concept", aliases=("模型",))
    big_model = Entity(id="big-model", entity_type="concept", aliases=("大模型",))

    occurrences = recall_occurrences(segments, [model, big_model])
    assert [(item.surface, item.start, item.end) for item in occurrences] == [
        ("大模型", 0, 3), ("模型", 4, 6)]
    assert [item.candidate_ids for item in occurrences] == [
        ("big-model",), ("model",)]

    # Without the longer known term the existing terminology rule still lets
    # the shorter term match inside the compound.
    short_only = recall_occurrences(segments, [model])
    assert [(item.start, item.end) for item in short_only] == [(1, 3), (4, 6)]

    # A protected known compound supplied outside the entity list protects
    # exactly like a longer entity alias.
    protected = recall_occurrences(
        segments, [model], known_terms=["大模型"])
    assert [(item.start, item.end) for item in protected] == [(4, 6)]
    assert protected[0].candidate_ids == ("model",)

    latin = recall_occurrences(
        {"seg-2": "New York and York."},
        [Entity("new-york", "place", ("New York",)),
         Entity("york", "place", ("York",))])
    assert [(item.surface, item.candidate_ids) for item in latin] == [
        ("New York", ("new-york",)), ("York", ("york",))]


def test_source_changes_drop_stale_offsets_by_uid_and_original_text():
    original = "Intro. Poetry is here."
    segments = {"seg-1": original}
    entity = Entity(id="poetry-work", entity_type="book", aliases=("Poetry",))
    occurrence = recall_occurrences(segments, [entity])[0]
    assert revalidate_occurrences([occurrence], segments) == [occurrence]

    # Text changed after the span: the same offset still holds the original
    # surface, so the occurrence remains valid.
    appended = {"seg-1": original + " More words."}
    assert revalidate_occurrences([occurrence], appended) == [occurrence]

    # Insertion before the occurrence makes the old index stale: it must be
    # dropped even though the original word still exists later in the segment.
    shifted = {"seg-1": "A much longer introduction. Poetry is here."}
    assert revalidate_occurrences([occurrence], shifted) == []
    assert revalidate_occurrences([occurrence], {"other-uid": original}) == []

    # A fresh recall finds the new span; stale offsets are never reused.
    fresh = recall_occurrences(shifted, [entity])
    assert len(fresh) == 1
    assert shifted["seg-1"][fresh[0].start:fresh[0].end] == "Poetry"
    stale_result = apply_disambiguation(
        [occurrence], [entity],
        [{"segment_uid": "seg-1", "start": occurrence.start,
          "end": occurrence.end, "entity_id": "poetry-work",
          "quote": "Poetry"}],
        shifted)
    assert not stale_result.accepted
    assert stale_result.rejected[0]["reason"] == "stale_occurrence"


def test_disambiguation_validates_entity_id_quote_and_position():
    segment = "Poetry was read. Later Poetry arrived."
    segments = {"seg-1": segment}
    entities = [
        Entity(id="magazine", entity_type="book", aliases=("Poetry",)),
        Entity(id="someone", entity_type="person", aliases=("Someone",)),
    ]
    occurrences = recall_occurrences(segments, entities)
    first = occurrences[0]
    second = occurrences[1]
    base = {"segment_uid": "seg-1", "start": first.start, "end": first.end}

    # A valid exact quote or a larger quote covering the occurrence is accepted
    # as a proposed inference (not automatically confirmed).
    exact = apply_disambiguation(
        occurrences, entities,
        [{**base, "entity_id": "magazine", "quote": "Poetry"}], segments)
    assert exact.accepted_count == 1 and not exact.rejected
    assert exact.occurrences[0].status == "proposed"
    larger = apply_disambiguation(
        occurrences, entities,
        [DisambiguationProposal(
            entity_id="magazine", quote="Poetry was read.",
            segment_uid="seg-1", start=first.start, end=first.end)],
        segments)
    assert larger.accepted_count == 1 and not larger.rejected

    # Unknown/non-candidate IDs and missing/mistyped quotes are rejected.
    cases = [
        ({**base, "entity_id": "ghost", "quote": "Poetry"}, "unknown_entity"),
        ({**base, "entity_id": "someone", "quote": "Poetry"}, "not_a_candidate"),
        ({**base, "entity_id": "magazine", "quote": "Not in source"},
         "quote_not_in_source"),
        ({**base, "entity_id": "magazine"}, "missing_quote"),
        # Quote exists in the source but belongs to the second occurrence;
        # it does not cover the first occurrence's span.
        ({**base, "entity_id": "magazine", "quote": "Later Poetry arrived."},
         "quote_position_mismatch"),
        # Wrong span for an existing occurrence.
        ({"segment_uid": "seg-1", "start": first.start + 1,
          "end": first.end + 1, "entity_id": "magazine", "quote": "Poetry"},
         "position_mismatch"),
        ({"occurrence_index": 0, "start": first.start + 1, "end": first.end + 1,
          "entity_id": "magazine", "quote": "Poetry"}, "position_mismatch"),
    ]
    for proposal, reason in cases:
        result = apply_disambiguation(
            occurrences, entities, [proposal], segments)
        assert not result.accepted, proposal
        assert result.rejected and result.rejected[0]["reason"] == reason, (
            proposal, result.rejected)
        # Rejected input never mutates the occurrence decision.
        assert result.occurrences[0] == first

    # The alias is the same interface and each occurrence keeps its own span.
    assert disambiguate_occurrences is apply_disambiguation
    independent = apply_disambiguation(
        occurrences, entities,
        [
            {"segment_uid": "seg-1", "start": first.start, "end": first.end,
             "entity_id": "magazine", "quote": "Poetry"},
            {"segment_uid": "seg-1", "start": second.start,
             "end": second.end, "entity_id": "magazine",
             "quote": "Later Poetry arrived."},
        ],
        segments)
    assert independent.accepted_count == 2
    assert independent.occurrences[0].span != independent.occurrences[1].span
    assert all(isinstance(item, Occurrence) for item in independent.occurrences)
