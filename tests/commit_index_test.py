"""#656 · incremental commit-path indexes and read-only views.

These tests pin the *equivalence* of the replacements, not their speed:

* ``FindingsBySegment`` must answer exactly what the per-batch linear scan it
  replaced answered, for both key rules the two call sites use;
* ``ParagraphsView``/``PairsView``/``FindingsView`` must expose exactly the list
  the old copy built -- same length, same order, same masking, same snapshot;
* ``KnownFormsIndex`` must contain exactly the forms the per-batch rebuild
  produced, including the in-flight extraction contribution.

A randomised differential test is used wherever a simple formula exists, so a
change in either the index or the reference shows up as a mismatch instead of a
silently different pipeline.
"""
from __future__ import annotations

import random

import pytest

from folith import knowledge as _knowledge
from folith.engine import commit_index as ci


# --------------------------------------------------------------------------- #
# FindingsBySegment
# --------------------------------------------------------------------------- #
def _reference_first(findings, segment_id):
    return [f for f in findings
            if f.get("segment_id", f.get("segment_index")) == segment_id]


def _reference_any(findings, segment_id):
    return [f for f in findings
            if f.get("segment_index") == segment_id or f.get("segment_id") == segment_id]


def _random_findings(rng, count):
    out = []
    for position in range(count):
        shape = rng.choice(("both", "index_only", "id_only", "id_none", "string", "list"))
        segment = rng.randrange(0, 25)
        if shape == "both":
            out.append({"segment_id": segment, "segment_index": segment,
                        "n": position})
        elif shape == "index_only":
            out.append({"segment_index": segment, "n": position})
        elif shape == "id_only":
            out.append({"segment_id": segment, "n": position})
        elif shape == "id_none":
            # A present-but-None segment_id must NOT fall back to segment_index
            # for the commit path's rule, but does match "index" for the
            # evidence surface's rule when the index agrees.
            out.append({"segment_id": None, "segment_index": segment,
                        "n": position})
        elif shape == "string":
            out.append({"segment_id": str(segment), "n": position})
        else:
            out.append({"segment_id": [segment], "segment_index": segment,
                        "n": position})
    return out


@pytest.mark.parametrize("mode,reference", [
    (ci.KEY_MODE_FIRST, _reference_first),
    (ci.KEY_MODE_ANY, _reference_any),
])
def test_index_answers_exactly_what_the_scan_answered(mode, reference):
    rng = random.Random(20261130)
    for _ in range(40):
        findings = _random_findings(rng, rng.randrange(0, 60))
        index = ci.FindingsBySegment(findings, mode=mode)
        for segment_id in range(0, 27):
            assert index.by_segment(segment_id) == reference(findings, segment_id)


@pytest.mark.parametrize("mode,reference", [
    (ci.KEY_MODE_FIRST, _reference_first),
    (ci.KEY_MODE_ANY, _reference_any),
])
def test_index_stays_correct_when_queried_between_appends(mode, reference):
    """Incremental maintenance must not depend on a single final sync."""
    rng = random.Random(7)
    findings = []
    index = ci.FindingsBySegment(findings, mode=mode)
    for _ in range(30):
        for _ in range(rng.randrange(0, 5)):
            findings.append({"segment_id": rng.randrange(0, 12),
                             "segment_index": rng.randrange(0, 12),
                             "n": len(findings)})
        for segment_id in range(0, 13):
            assert index.by_segment(segment_id) == reference(findings, segment_id)


def test_index_rebuilds_when_the_list_shrinks():
    findings = [{"segment_id": 1}, {"segment_id": 2}]
    index = ci.FindingsBySegment(findings)
    assert index.by_segment(1) == [{"segment_id": 1}]
    del findings[1]
    assert index.by_segment(2) == []
    assert index.by_segment(1) == [{"segment_id": 1}]


def test_upto_bounds_the_answer_to_an_earlier_snapshot():
    findings = [{"segment_id": 1, "n": 0}]
    index = ci.FindingsBySegment(findings)
    assert len(index.by_segment(1)) == 1
    findings.append({"segment_id": 1, "n": 1})
    # ``upto=1`` is the snapshot a list copy taken before the append would hold.
    assert index.by_segment(1, upto=1) == [{"segment_id": 1, "n": 0}]
    assert index.by_segment(1) == [{"segment_id": 1, "n": 0}, {"segment_id": 1, "n": 1}]


def test_bool_and_int_share_a_key_exactly_like_equality():
    findings = [{"segment_id": True}, {"segment_id": 1}]
    index = ci.FindingsBySegment(findings)
    # ``True == 1`` in the scan, so both match -- and the index must agree.
    assert index.by_segment(1) == findings


# --------------------------------------------------------------------------- #
# read-only views
# --------------------------------------------------------------------------- #
def test_paragraphs_view_masks_blocked_indexes_and_freezes_length():
    paragraphs = ["a", "b", "c"]
    view = ci.ParagraphsView(paragraphs, {1})
    assert len(view) == 3
    assert list(view) == ["a", "", "c"]
    paragraphs.append("d")
    assert len(view) == 3
    assert view[1] == ""


def test_pairs_view_matches_the_materialised_list():
    rng = random.Random(11)
    for _ in range(50):
        committed = [{"source": f"s{i}", "target": f"t{i}"} for i in range(rng.randrange(0, 8))]
        batch = [{"source": f"b{i}", "target": f"bt{i}"} for i in range(rng.randrange(0, 4))]
        blocked = {i for i in range(0, 12) if rng.random() < 0.2}
        view = ci.PairsView(committed, batch, blocked)
        # The expression the old code built, verbatim.
        expected = []
        for index, pair in enumerate(list(committed) + list(batch)):
            if index not in blocked:
                expected.append(pair)
            else:
                masked = dict(pair)
                for key in ("source", "target", "initial_target",
                            "accepted_target", "suggested_target"):
                    masked[key] = ""
                expected.append(masked)
        assert len(view) == len(expected)
        assert [view[i] for i in range(len(view))] == expected


def test_findings_view_matches_the_filtered_list_and_for_segment():
    rng = random.Random(13)
    for _ in range(40):
        findings = []
        for position in range(rng.randrange(0, 30)):
            kind = rng.choice(("gate", "review", "check"))
            segment = rng.randrange(0, 8)
            findings.append({"type": f"{kind}", "segment_index": segment,
                             "segment_id": segment if kind == "review" else None,
                             "n": position})
        blocked = {segment for segment in range(0, 8) if rng.random() < 0.3}
        view = ci.FindingsView(findings, blocked)
        expected = [
            finding for finding in findings
            if not (isinstance(finding, dict)
                    and finding.get("type") == "source_quality_gate"
                    and isinstance(finding.get("segment_index"), int)
                    and not isinstance(finding.get("segment_index"), bool)
                    and finding.get("segment_index") in blocked)
        ]
        assert list(view) == expected
        assert len(view) == len(expected)
        for segment in range(0, 8):
            assert view.for_segment(segment) == [
                finding for finding in expected
                if finding.get("segment_index") == segment
                or finding.get("segment_id") == segment]


def test_findings_view_freezes_the_snapshot_at_construction():
    findings = [{"type": "check", "segment_index": 0, "n": 0}]
    view = ci.FindingsView(findings)
    findings.append({"type": "check", "segment_index": 0, "n": 1})
    assert list(view) == [{"type": "check", "segment_index": 0, "n": 0}]
    assert view.for_segment(0) == [{"type": "check", "segment_index": 0, "n": 0}]


# --------------------------------------------------------------------------- #
# KnownFormsIndex
# --------------------------------------------------------------------------- #
def _reference_forms(glossary, candidates, records, pending_sources):
    forms = {str(entry.get("source") or "").casefold()
             for entry in glossary if isinstance(entry, dict)}
    forms.update(
        str(item.get("source") or item.get("source_expression") or "").casefold()
        for item in candidates if isinstance(item, dict))
    for record in records:
        forms.add(str(record.get("source_form") or "").casefold())
        forms.update(str(alias or "").casefold()
                     for alias in record.get("aliases") or [])
    for source in pending_sources:
        forms.update(form.casefold()
                     for form in _knowledge.named_source_forms(source))
    forms.discard("")
    return forms


def test_known_forms_matches_the_per_batch_rebuild():
    glossary = [{"source": "Alpha"}, {"source": "Beta"}, {}]
    candidates = [{"source": "Gamma"}, {"source_expression": "Delta"}, {}]
    records = [{"source_form": "Epsilon", "aliases": ["Eps"]},
               {"source_form": "Zeta", "aliases": []}]
    pending = ["The Archive of Omicron keeps records."]

    index = ci.KnownFormsIndex(glossary)
    index.refresh_candidates(candidates)
    index.refresh_records(records)
    index.set_pending(form.casefold()
                      for source in pending
                      for form in _knowledge.named_source_forms(source))

    expected = _reference_forms(glossary, candidates, records, pending)
    for form in expected:
        assert form in index, form
    assert "epsilon" in index
    assert "eps" in index
    assert "" not in index


def test_known_forms_tracks_growth_and_pending_replacement():
    glossary = [{"source": "Alpha"}]
    candidates = [{"source": "Gamma"}]
    records = []
    index = ci.KnownFormsIndex(glossary)
    index.refresh_candidates(candidates)
    index.refresh_records(records)
    index.set_pending(["lambda"])
    assert "lambda" in index

    candidates.append({"source": "Gamma2"})
    records.append({"source_form": "Eta", "aliases": ["E2"]})
    index.set_pending([])
    index.refresh_candidates(candidates)
    index.refresh_records(records)
    assert "gamma2" in index
    assert "eta" in index
    assert "e2" in index
    assert "lambda" not in index


def test_known_forms_agrees_with_batch_knowledge_signals():
    """The ``normalized`` fast path must not change the signal decision."""
    forms = ci.KnownFormsIndex([{"source": "Archive"}])
    forms.set_pending([])
    sources = ["The Archive of Omicron keeps records.",
               "A new Nimbus appears here."]
    plain = {str(item).casefold() for item in ["Archive"]}
    assert (_knowledge.batch_knowledge_signals(sources, known_forms=forms)
            == _knowledge.batch_knowledge_signals(sources, known_forms=plain))


def test_entity_registry_observe_never_rewrites_an_existing_record_identity():
    """The incrementality of ``KnownFormsIndex`` rests on this invariant."""
    from folith.entity_registry import EntityRegistry

    registry = EntityRegistry([])
    registry.observe("Omicron", "奥米克戎")
    identity = [(record["source_form"], list(record["aliases"]))
                for record in registry.records]
    registry.observe("Omicron", "奥米克隆")
    registry.observe("Nimbus", "雨云")
    assert identity == [("Omicron", [])]
    # The first record's identity is untouched; only a new record was appended.
    assert (registry.records[0]["source_form"],
            registry.records[0]["aliases"]) == ("Omicron", [])
    assert [record["source_form"] for record in registry.records] == ["Omicron", "Nimbus"]
