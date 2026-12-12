"""#675 first slice: difficulty routing for editorial polish."""
from __future__ import annotations

import copy

from folith.editorial_polish import (
    DEFAULT_MAX_FRACTION,
    DEFAULT_THRESHOLD,
    EditorialPolishConfig,
    config_from_pipeline,
    route_editorial_polish,
    score_segment_difficulty,
    selected_segment_ids,
)

_SHORT = {"segment_id": "s1", "source": "A short sentence."}
_MEDIUM = {
    "segment_id": "s2",
    "source": ("The committee reviewed the proposal, considered the budget, and "
               "approved it after a long discussion."),
}
_HARD = {
    "segment_id": "s3",
    "source": (
        "Although the committee had reviewed the proposal, the budget, and the "
        "timeline, it nevertheless postponed the decision, because the evidence, "
        "the projections, and the assumptions behind the forecast remained "
        "contested, ambiguous, and -- in the view of several members -- "
        "insufficiently grounded in the record."
    ),
}
_TERMS = (
    "latent semantic index", "ontology alignment", "retrieval augmented generation",
    "cross-lingual embedding", "annotation protocol", "inter-annotator agreement",
    "ontology mapping", "evaluation rubric",
)
_TERM_DENSE = {
    "segment_id": "s4",
    "source": (
        "The calibration of the latent semantic index, the ontology alignment, the "
        "retrieval augmented generation pipeline, and the cross-lingual embedding "
        "projection required a careful comparison of the annotation protocol, the "
        "inter-annotator agreement, the ontology mapping, and the evaluation rubric."
    ),
}


def _enabled(**overrides) -> EditorialPolishConfig:
    values = {"enabled": True}
    values.update(overrides)
    return EditorialPolishConfig(**values)


def test_default_switch_is_off_and_does_no_scoring():
    route = route_editorial_polish([_SHORT, _HARD])
    assert route.enabled is False
    assert route.selected == ()
    assert route.scores == ()
    assert route.skipped_reason == "disabled"
    assert selected_segment_ids(route) == ()


def test_config_defaults_and_nested_flat_resolution():
    default = config_from_pipeline(None)
    assert default == EditorialPolishConfig()
    assert default.enabled is False
    assert default.threshold == DEFAULT_THRESHOLD
    assert default.max_fraction == DEFAULT_MAX_FRACTION
    assert default.skip_human_edited is True

    nested = config_from_pipeline({
        "editorial_polish": {
            "enabled": True,
            "threshold": 0.42,
            "max_fraction": 0.2,
            "skip_human_edited": False,
        },
    })
    assert nested == EditorialPolishConfig(
        enabled=True, threshold=0.42, max_fraction=0.2,
        skip_human_edited=False)

    flat = config_from_pipeline({
        "editorial_polish_enabled": "yes",
        "editorial_polish_threshold": "0.5",
        "editorial_polish_max_fraction": "0.1",
        "editorial_polish_skip_human_edited": "off",
    })
    assert flat.enabled is True
    assert flat.threshold == 0.5
    assert flat.max_fraction == 0.1
    assert flat.skip_human_edited is False

    explicit = config_from_pipeline(
        {"editorial_polish": {"enabled": True, "threshold": 0.1}},
        enabled=False, threshold=0.9)
    assert explicit.enabled is False
    assert explicit.threshold == 0.9


def test_invalid_config_values_fall_back_safely():
    config = config_from_pipeline({
        "editorial_polish": {
            "enabled": "maybe",
            "threshold": "not-a-number",
            "max_fraction": 9,
            "skip_human_edited": 7,
        },
    })
    assert config.enabled is False
    assert config.threshold == DEFAULT_THRESHOLD
    assert config.max_fraction == 1.0
    assert config.skip_human_edited is True


def test_explicit_config_values_are_normalized():
    assert config_from_pipeline(None, enabled="false").enabled is False
    assert config_from_pipeline(None, enabled="no").enabled is False
    assert config_from_pipeline(None, enabled="true").enabled is True
    assert config_from_pipeline(None, enabled="off").enabled is False
    assert config_from_pipeline(None, threshold="0.5").threshold == 0.5
    assert config_from_pipeline(None, max_fraction="0.2").max_fraction == 0.2
    assert config_from_pipeline(
        None, skip_human_edited="off").skip_human_edited is False


def test_non_finite_explicit_config_falls_back_safely():
    assert config_from_pipeline(None, enabled=float("nan")).enabled is False
    assert config_from_pipeline(None, enabled=float("inf")).enabled is False
    assert config_from_pipeline(
        None, threshold=float("nan")).threshold == DEFAULT_THRESHOLD
    assert config_from_pipeline(
        None, threshold="not-a-number").threshold == DEFAULT_THRESHOLD
    assert config_from_pipeline(
        None, max_fraction=float("inf")).max_fraction == DEFAULT_MAX_FRACTION
    assert config_from_pipeline({
        "editorial_polish": {"enabled": float("nan")},
    }).enabled is False


def test_short_and_medium_segments_stay_out_of_the_polish_slice():
    route = route_editorial_polish([_SHORT, _MEDIUM], config=_enabled())
    assert route.selected == ()
    assert route.skipped_reason == "below_threshold"
    scores = {item.segment_id: item.score for item in route.scores}
    assert scores["s1"] < DEFAULT_THRESHOLD
    assert scores["s2"] < DEFAULT_THRESHOLD


def test_hard_long_clause_and_term_dense_segments_are_selected():
    route = route_editorial_polish(
        [_SHORT, _HARD, _TERM_DENSE],
        config=_enabled(max_fraction=1.0), glossary=_TERMS)
    assert route.selected == (1, 2)
    assert selected_segment_ids(route) == ("s3", "s4")
    scores = {item.segment_id: item.score for item in route.scores}
    assert scores["s3"] >= DEFAULT_THRESHOLD
    assert scores["s4"] >= DEFAULT_THRESHOLD
    reasons = {item.segment_id: item.reasons for item in route.scores}
    assert "long_sentence" in reasons["s3"]
    assert "clause_count" in reasons["s3"]
    assert "term_density" in reasons["s4"]


def test_max_fraction_caps_the_selected_slice():
    hard = [dict(_HARD, segment_id=f"h{index}") for index in range(6)]
    route = route_editorial_polish(hard, config=_enabled(max_fraction=0.35))
    assert len(route.selected) == 2  # floor(6 * 0.35); ceil would be 3
    assert route.selected == (0, 1)


def test_max_fraction_small_batch_boundaries():
    expected = {1: 1, 2: 1, 3: 1, 6: 2, 20: 7}
    for count, selected in expected.items():
        hard = [dict(_HARD, segment_id=f"h{index}") for index in range(count)]
        route = route_editorial_polish(
            hard, config=_enabled(max_fraction=0.35))
        assert len(route.selected) == selected, count
        if count >= 3:
            assert len(route.selected) <= count * 0.35, count


def test_zero_fraction_disables_selection_with_a_reason():
    route = route_editorial_polish(
        [_HARD], config=_enabled(max_fraction=0.0))
    assert route.selected == ()
    assert route.skipped_reason == "max_fraction_zero"


def test_human_readonly_locked_and_excluded_segments_are_never_routed():
    pairs = [
        dict(_HARD, segment_id="human_edited", human_edited=True,
             reviewed=False, review_status="not_reviewed",
             target_provenance="human_edit"),
        dict(_HARD, segment_id="human_provenance", human_edited=False,
             reviewed=False, target_provenance="human_edit"),
        dict(_HARD, segment_id="human_accepted", human_accepted=True,
             accepted_by_human="user"),
        dict(_HARD, segment_id="readonly", readonly=True),
        dict(_HARD, segment_id="locked", locked=True),
        dict(_HARD, segment_id="excluded", excluded=True),
        dict(_HARD, segment_id="eligible"),
    ]
    route = route_editorial_polish(pairs, config=_enabled())
    assert route.selected == (6,)
    skipped = {item.segment_id: item.skipped for item in route.scores}
    assert skipped == {
        "human_edited": "human_edited",
        "human_provenance": "human_edited",
        "human_accepted": "human_accepted",
        "readonly": "readonly",
        "locked": "readonly",
        "excluded": "excluded",
        "eligible": "",
    }


def test_machine_reviewed_segments_are_not_human_protected():
    pairs = [
        dict(_HARD, segment_id="reviewed_clean", reviewed=True,
             review_status="reviewed_clean", target_provenance="reviewed"),
        dict(_HARD, segment_id="reviewed_status", review_status="reviewed"),
        dict(_HARD, segment_id="approved", review_status="approved"),
        dict(_HARD, segment_id="reviewed_human", review_status="reviewed_human"),
    ]
    route = route_editorial_polish(
        pairs, config=_enabled(max_fraction=1.0))
    # Machine review is reproducible and must not be mistaken for human work;
    # approved / reviewed_human are explicit human states and stay protected.
    assert route.selected == (0, 1)
    skipped = {item.segment_id: item.skipped for item in route.scores}
    assert skipped == {
        "reviewed_clean": "",
        "reviewed_status": "",
        "approved": "human_accepted",
        "reviewed_human": "human_edited",
    }


def test_skip_human_edited_false_is_an_explicit_opt_in():
    pair = dict(_HARD, segment_id="human", human_edited=True, reviewed=False,
                review_status="not_reviewed", target_provenance="human_edit")
    route = route_editorial_polish(
        [pair], config=_enabled(skip_human_edited=False))
    assert route.selected == (0,)
    assert route.scores[0].skipped == ""


def test_findings_and_low_confidence_increase_the_score():
    baseline = score_segment_difficulty(_HARD, index=0)
    with_finding = score_segment_difficulty(
        _HARD, index=0,
        findings=[{"segment_index": 0, "severity": "blocking"}])
    with_confidence = score_segment_difficulty(
        dict(_HARD, qe_score=0.2), index=0)
    assert with_finding.score > baseline.score
    assert "blocking_finding" in with_finding.reasons
    assert with_confidence.score > baseline.score
    assert "low_confidence" in with_confidence.reasons
    assert with_finding.score <= 1.0


def test_closed_findings_are_not_difficulty():
    baseline = score_segment_difficulty(_HARD, index=0)
    for status in ("resolved", "dismissed", "stale"):
        closed = score_segment_difficulty(
            _HARD, index=0,
            findings=[{"segment_index": 0, "severity": "blocking",
                       "status": status}])
        assert closed.score == baseline.score, status
        assert "blocking_finding" not in closed.reasons, status
    # Normalized findings always carry subject_id; honour it as an alias for
    # segment_id when the latter is absent.
    by_subject = score_segment_difficulty(
        _HARD, index=0,
        findings=[{"subject_id": "s3", "severity": "blocking"}])
    assert by_subject.score > baseline.score
    assert "blocking_finding" in by_subject.reasons


def test_score_is_deterministic_bounded_and_does_not_mutate_input():
    pair = dict(_HARD)
    before = copy.deepcopy(pair)
    first = score_segment_difficulty(pair, index=0, glossary=_TERMS)
    second = score_segment_difficulty(pair, index=0, glossary=_TERMS)
    assert first == second
    assert 0.0 <= first.score <= 1.0
    assert pair == before


def test_cjk_long_sentence_is_scored_as_difficult():
    short = {"segment_id": "c1", "source": "短句。"}
    long = {
        "segment_id": "c2",
        "source": (
            "尽管委员会已经审阅了提案、预算和时间表，但仍然推迟了决定，因为证据、"
            "预测以及预测背后的假设仍然存在争议、含糊不清，而且在几位成员看来，"
            "这些假设在记录中缺乏充分依据。"
        ),
    }
    short_score = score_segment_difficulty(short, index=0).score
    long_score = score_segment_difficulty(long, index=0).score
    assert short_score < DEFAULT_THRESHOLD
    assert long_score > short_score


def test_segment_id_filter_and_missing_fields_are_safe():
    pairs = [_SHORT, _HARD, None, _TERM_DENSE]
    route = route_editorial_polish(
        pairs, config=_enabled(max_fraction=1.0), glossary=_TERMS,
        segment_ids=[1, 3, 99, True])
    assert route.selected == (1, 3)
    assert {item.index for item in route.scores} == {1, 3}
    # A non-mapping pair is reported, not raised.
    loose = route_editorial_polish(
        pairs, config=_enabled(), segment_ids=[2])
    assert loose.selected == ()
    assert loose.scores[0].skipped == "not_a_pair"


def test_empty_batch_has_no_candidates_and_threshold_is_inclusive():
    empty = route_editorial_polish([], config=_enabled())
    assert empty.enabled is True
    assert empty.selected == ()
    assert empty.scores == ()
    assert empty.skipped_reason == "no_candidates"

    score = score_segment_difficulty(_HARD, index=0).score
    at = route_editorial_polish(
        [_HARD], config=_enabled(threshold=score, max_fraction=1.0))
    assert at.selected == (0,)
    above = route_editorial_polish(
        [_HARD], config=_enabled(threshold=score + 1e-6, max_fraction=1.0))
    assert above.selected == ()
    assert above.skipped_reason == "below_threshold"


def test_direct_config_bounds_are_normalized():
    hard = [dict(_HARD, segment_id=f"h{index}") for index in range(4)]
    negative = route_editorial_polish(
        hard, config=EditorialPolishConfig(enabled=True, max_fraction=-0.5))
    assert negative.selected == ()
    assert negative.skipped_reason == "max_fraction_zero"

    non_finite = route_editorial_polish(
        hard, config=EditorialPolishConfig(
            enabled=True, max_fraction=float("nan")))
    assert len(non_finite.selected) == 1  # falls back to 0.35, floor(4 * .35)
    assert non_finite.skipped_reason == ""

    disabled = route_editorial_polish(
        [_HARD], config=EditorialPolishConfig(enabled="false"))
    assert disabled.skipped_reason == "disabled"


def test_route_to_dict_is_json_serialisable():
    import json

    route = route_editorial_polish(
        [_SHORT, _HARD], config=_enabled(), glossary=_TERMS)
    payload = route.to_dict()
    assert payload["enabled"] is True
    assert payload["selected"] == [1]
    assert payload["selected_segment_ids"] == ["s3"]
    assert payload["scores"][1]["reasons"]
    json.dumps(payload)


def test_to_dict_selected_ids_follow_selected_order():
    pairs = [dict(_HARD, segment_id=f"id{index}") for index in range(3)]
    route = route_editorial_polish(
        pairs, config=_enabled(max_fraction=1.0), segment_ids=[2, 0, 1])
    payload = route.to_dict()
    assert payload["selected"] == [0, 1, 2]
    assert payload["selected_segment_ids"] == ["id0", "id1", "id2"]
    assert selected_segment_ids(route) == ("id0", "id1", "id2")
