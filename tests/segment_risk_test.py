"""Tests for segment-level review risk scoring with reasons (#471)."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from folith import segment_risk as risk


def _pair(**extra):
    pair = {"source": "The source.", "target": "译文。", "segment_id": 4}
    pair.update(extra)
    return pair


def _finding(severity="actionable", **extra):
    finding = {
        "segment_index": 0,
        "segment_id": 0,
        "severity": severity,
        "type": "check",
        "category": "semantic_accuracy",
        "summary": "problem",
        "status": "open",
    }
    finding.update(extra)
    return finding


def _codes(result):
    return [signal.code for signal in result.reasons]


# ---------------------------------------------------------------------------
# Nothing to see: an unflagged segment stays unflagged
# ---------------------------------------------------------------------------

def test_no_signal_is_not_flagged_and_has_no_reasons():
    result = risk.assess_segment(_pair(), index=0)
    assert result.flagged is False
    assert result.score == 0.0
    assert result.reasons == ()
    assert risk.describe_risk(result) == ""


def test_clean_tm_exact_and_reviewed_segment_is_not_a_risk():
    result = risk.assess_segment(
        _pair(tm_match="exact", from_tm=True), index=0)
    assert result.flagged is False
    assert result.reasons == ()


def test_resolved_finding_is_not_a_risk():
    result = risk.assess_segment(
        _pair(), index=0,
        findings=[_finding(status="resolved", resolved=True)])
    assert result.flagged is False


# ---------------------------------------------------------------------------
# Each signal alone can flag, with its weight and reason text
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("finding,code", [
    (_finding(severity="blocking"), "blocking_findings"),
    (_finding(severity="actionable"), "actionable_findings"),
    (_finding(type="glossary", category="terminology_consistency",
              detector="Terminology QA"), "term_violation"),
    (_finding(type="entity_conflict", category="terminology_consistency",
              detector="Entity Registry QA"), "entity_conflict"),
    (_finding(type="review", category="semantic_accuracy",
              detector="Semantic QA"), "reviewer_finding"),
    (_finding(type="source_quality_gate", severity="actionable"),
     "source_quality_flag"),
])
def test_finding_signal_alone_flags(finding, code):
    result = risk.assess_segment(_pair(), index=0, findings=[finding])
    assert result.flagged is True
    assert _codes(result) == [code]
    assert result.score == pytest.approx(risk.SIGNAL_WEIGHTS[code], abs=1e-3)
    text = risk.describe_risk(result)
    assert risk.signal_label(code) in text
    assert f"{result.score:.2f}" in text


@pytest.mark.parametrize("pair,code", [
    (_pair(tm_match="fuzzy", tm_score=0.72), "tm_fuzzy"),
    (_pair(tm_match="context_conflict"), "tm_context_conflict"),
    (_pair(qe_score=0.20), "low_qe"),
])
def test_tm_and_qe_signal_alone_flags(pair, code):
    result = risk.assess_segment(pair, index=0)
    assert result.flagged is True
    assert code in _codes(result)
    assert result.reasons[0].reason_text()


def test_difficulty_signal_alone_flags():
    result = risk.assess_segment(
        _pair(), index=0,
        difficulty={"score": 0.60, "reasons": ["long_sentence"]})
    assert result.flagged is True
    assert _codes(result) == ["difficulty"]
    assert result.score == pytest.approx(0.60, abs=1e-3)


def test_optional_editorial_polish_dependency_is_used_when_present(monkeypatch):
    fake = SimpleNamespace(
        score_segment_difficulty=lambda pair, **kwargs: SimpleNamespace(
            score=0.58, reasons=("long_sentence", "term_density")))
    monkeypatch.setitem(sys.modules, "folith.editorial_polish", fake)
    result = risk.assess_segment(_pair(), index=0)
    assert _codes(result) == ["difficulty"]
    assert result.reasons[0].weight == pytest.approx(0.58, abs=1e-3)


def test_optional_editorial_polish_absence_does_not_break_scoring(monkeypatch):
    monkeypatch.setitem(sys.modules, "folith.editorial_polish", None)
    result = risk.assess_segment(_pair(), index=0)
    assert result.flagged is False


# ---------------------------------------------------------------------------
# Combination and cap
# ---------------------------------------------------------------------------

def test_combined_signals_are_all_reported_and_capped():
    result = risk.assess_segment(
        _pair(tm_match="fuzzy", qe_score=0.2), index=0,
        findings=[
            _finding(severity="blocking"),
            _finding(type="glossary", detector="Terminology QA",
                     category="terminology_consistency"),
            _finding(type="review", detector="Semantic QA",
                     category="semantic_accuracy"),
        ],
        difficulty=0.55,
    )
    assert result.flagged is True
    assert result.score <= 1.0
    assert set(_codes(result)) == {
        "blocking_findings", "term_violation", "reviewer_finding",
        "tm_fuzzy", "low_qe", "difficulty",
    }
    weights = [signal.weight for signal in result.reasons]
    assert weights == sorted(weights, reverse=True)


def test_multiple_segment_findings_are_scoped_and_counted():
    pair = _pair()
    other = _finding(segment_index=9, segment_id=9, severity="blocking")
    own = [
        _finding(segment_index=0, segment_id=4, severity="blocking"),
        _finding(segment_index=0, segment_id=4, severity="blocking"),
    ]
    result = risk.assess_segment(pair, index=0, findings=[other, *own])
    signal = result.reasons[0]
    assert signal.code == "blocking_findings"
    assert signal.detail == "2 finding(s)"


# ---------------------------------------------------------------------------
# Protected segments, report shape, stable ids
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("pair,reason", [
    ({"readonly": True}, "readonly"),
    ({"locked": True}, "locked"),
    ({"excluded": True}, "excluded"),
    ({"human_accepted": True}, "human_edited"),
    ({"target_provenance": "human_edit"}, "human_edited"),
])
def test_protected_segments_are_not_flagged(pair, reason):
    result = risk.assess_segment(_pair(**pair), index=0)
    assert result.skipped == reason
    assert result.flagged is False


def test_finding_scalar_index_is_canonical_not_double_mapped():
    """A finding with segment_index=0, segment_id=4 must not also flag index 4."""
    pairs = [_pair(segment_id=4)]
    pairs.extend(_pair(segment_id=100 + i) for i in range(1, 5))
    finding = _finding(segment_index=0, segment_id=4, severity="blocking")
    report = risk.assess_segments(pairs, findings=[finding])
    assert [item.index for item in report.flagged] == [0]
    assert report.flagged[0].segment_id == 4


def test_id_only_finding_maps_by_segment_id_not_index():
    pairs = [_pair(segment_id=42)]
    pairs.extend(_pair(segment_id=100 + i) for i in range(1, 44))
    finding = _finding(segment_index=None, segment_id=42, severity="blocking")
    report = risk.assess_segments(pairs, findings=[finding])
    assert [item.index for item in report.flagged] == [0]


def test_finding_explicit_multi_segment_list_is_used():
    pairs = [_pair(segment_id=4 + i) for i in range(5)]
    finding = _finding(segment_indexes=[1, 3], segment_id=4,
                       severity="blocking")
    report = risk.assess_segments(pairs, findings=[finding])
    assert [item.index for item in report.flagged] == [1, 3]


def test_public_low_risk_predicate_is_the_single_authority():
    assert risk.segment_is_low_risk(_pair(), findings=[]) is True
    assert risk.segment_is_low_risk(
        _pair(tm_match="fuzzy", tm_score=0.80), findings=[]) is False
    assert risk.segment_is_low_risk(
        _pair(), findings=[_finding(severity="blocking")]) is False
    assert risk.segment_is_low_risk(
        _pair(human_edited=True), findings=[]) is False
    assert risk.segment_is_low_risk(
        _pair(), findings=[], difficulty=0.60) is False
    assert risk.segment_is_low_risk(
        _pair(qe_score=0.20), findings=[]) is False


def test_report_returns_only_flagged_segments_and_counts():
    pairs = [
        _pair(segment_id=10),
        _pair(segment_id=11, tm_match="fuzzy"),
        _pair(segment_id=12),
    ]
    findings = [_finding(segment_index=2, segment_id=12, severity="blocking")]
    report = risk.assess_segments(pairs, findings=findings)
    assert [item.index for item in report.flagged] == [1, 2]
    assert report.scored == 3
    assert report.skipped == 0
    payload = report.to_dict()
    assert payload["flagged_count"] == 2
    assert payload["flagged"][0]["segment_id"] == 11
    assert payload["flagged"][0]["reasons"][0]["code"] == "tm_fuzzy"
    by_segment = report.by_segment()
    assert by_segment[1].segment_id == 11
    assert by_segment[2].segment_id == 12
    assert report.by_segment_id()[11].segment_id == 11
    assert report.by_segment_id()[12].segment_id == 12


def test_by_segment_never_mixes_index_with_another_segments_id():
    """index0/segment_id4 must not leak risk onto the clean pair at index4."""
    from folith import workbench_view

    pairs = [_pair(segment_id=4)]
    pairs.extend(_pair(segment_id=100 + i) for i in range(1, 5))
    finding = _finding(segment_index=0, segment_id=4, severity="blocking")
    report = risk.assess_segments(pairs, findings=[finding])

    assert set(report.by_segment()) == {0}
    assert report.by_segment()[0].segment_id == 4
    assert report.by_segment_id() == {4: report.by_segment()[0]}

    state = {
        "target_lang": "简体中文",
        "translation_core_review_required": True,
        "pairs": [
            {"segment_id": pair["segment_id"],
             "source": pair["source"], "target": pair["target"]}
            for pair in pairs
        ],
        "findings": [finding],
    }
    view = workbench_view.review_workbench_view(state)
    item4 = next(item for item in view["queue_items"]
                 if item.get("segment_index") == 4)
    assert item4.get("risk") is None


def test_report_accepts_difficulty_by_index_or_sequence():
    pairs = [_pair(segment_id=10), _pair(segment_id=11)]
    by_index = risk.assess_segments(pairs, difficulty={1: 0.5})
    assert [item.index for item in by_index.flagged] == [1]
    by_sequence = risk.assess_segments(pairs, difficulty=[0.0, 0.5])
    assert [item.index for item in by_sequence.flagged] == [1]


def test_report_dict_shape_is_stable():
    report = risk.assess_segments([_pair()], findings=[
        _finding(severity="blocking")])
    payload = report.to_dict()
    assert set(payload) == {
        "threshold", "flagged_count", "scored_count", "skipped_count", "flagged"}
    item = payload["flagged"][0]
    assert set(item) == {
        "segment_index", "segment_id", "score", "flagged", "skipped", "reasons"}
    assert set(item["reasons"][0]) == {"code", "label", "weight", "detail", "reason"}


def test_review_workbench_view_attaches_risk_to_flagged_segment():
    from folith import workbench_view

    state = {
        "target_lang": "简体中文",
        "translation_core_review_required": True,
        "pairs": [{
            "segment_id": 0, "source": "The source.", "target": "译文。",
            "review_status": "not_reviewed",
        }],
        "findings": [{
            "finding_id": "f-1", "segment_id": 0, "segment_index": 0,
            "severity": "actionable", "type": "check",
            "category": "semantic_accuracy", "summary": "问题",
            "reason": "问题", "status": "open",
        }],
    }
    view = workbench_view.review_workbench_view(state)
    assert view["segment_risk"]["flagged_count"] == 1
    assert view["segment_risk"]["flagged"][0]["segment_index"] == 0
    item = next(item for item in view["queue_items"]
                if item.get("segment_index") == 0)
    assert item["risk"]["flagged"] is True
    assert item["risk"]["reasons"][0]["code"] == "actionable_findings"


def test_review_workbench_view_has_empty_risk_for_clean_segment():
    from folith import workbench_view

    state = {
        "target_lang": "简体中文",
        "pairs": [{"segment_id": 0, "source": "A.", "target": "甲。"}],
        "findings": [],
    }
    view = workbench_view.review_workbench_view(state)
    assert view["segment_risk"]["flagged_count"] == 0
    assert view["segment_risk"]["flagged"] == []


def test_finding_with_only_segment_id_is_matched_to_pair_index():
    pairs = [_pair(segment_id=42)]
    finding = {
        "segment_id": 42, "severity": "blocking", "type": "check",
        "category": "semantic_accuracy", "status": "open", "summary": "x",
    }
    report = risk.assess_segments(pairs, findings=[finding])
    assert [item.index for item in report.flagged] == [0]
