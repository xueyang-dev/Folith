"""Contextual translation checks: per-segment statuses, hints and QA evidence."""
from __future__ import annotations

import pytest

from folith import concept_cards as cc
from folith import consistency, contextual_terms, finding_triage as ft
from folith import models, terminology

VARIANTS = [
    {"target": "银行", "context_cues": ["deposit"],
     "sense_label": "机构", "rationale": "存款机构"},
    {"target": "河岸", "context_cues": ["river"],
     "sense_label": "地形", "rationale": "河流边"},
]


def _bank_state():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["bank"], contextual_variants=VARIANTS,
        note="银行存款 vs 河岸")
    return state


def _records():
    return [{
        "id": "bank-1", "source_form": "bank", "aliases": [],
        "preferred_target": "", "accepted_variants": [],
        "status": "reviewed", "provenance": "generated_observation",
        "observations": [
            {"target": "银行", "segment_id": 0},
            {"target": "河岸", "segment_id": 1},
        ],
        "occurrences": [0, 1],
    }]


def _entry():
    return models.normalize_glossary_entry({
        "source": "bank", "target": "银行", "preferred": "银行",
        "status": "locked", "behavior": "translate", "scope": "global",
    })


def _card_decision(state):
    key = next(iter(state["cards"]))
    return state["cards"][key]


LEGAL_PAIRS = [
    {"source": "The bank deposit was large.", "target": "银行存款很多。",
     "initial_target": "银行存款很多。"},
    {"source": "The river bank was quiet.", "target": "河岸很安静。",
     "initial_target": "河岸很安静。"},
]


def test_checker_reports_legal_contextual_split_as_conforming():
    state = _bank_state()
    decision = _card_decision(state)
    checks = contextual_terms.check_segments(decision, LEGAL_PAIRS)
    assert [check["status"] for check in checks] == ["conforms", "conforms"]
    assert [check["label"] for check in checks] == ["符合", "符合"]
    assert [check["variant"] for check in checks] == ["银行", "河岸"]
    assert checks[0]["index"] == 0 and checks[1]["index"] == 1


def test_legal_contextual_split_has_zero_false_positives():
    state = _bank_state()
    assert consistency.findings(_records(), LEGAL_PAIRS, state) == []
    glossary = [_entry()]
    assert terminology.check_glossary_compliance(
        LEGAL_PAIRS[0]["source"], LEGAL_PAIRS[0]["target"], glossary,
        segment_id=0, concept_decisions=state) == []
    assert terminology.check_glossary_compliance(
        LEGAL_PAIRS[1]["source"], LEGAL_PAIRS[1]["target"], glossary,
        segment_id=1, concept_decisions=state) == []
    assert terminology.detect_glossary_conflicts(
        LEGAL_PAIRS, glossary, concept_decisions=state) == []
    assert terminology.terminology_consistency_summary(
        LEGAL_PAIRS, glossary, concept_decisions=state)[
            "inconsistent_segments"] == 0


UNREGISTERED_HINT = "没有找到已登记的译名，可能用了其他译名或作了省略"


def test_unregistered_translation_is_visible_as_informational_not_actionable():
    state = _bank_state()
    decision = _card_decision(state)
    pairs = [{"source": "The bank deposit was large.",
              "target": "金融机构存款很多。",
              "initial_target": "金融机构存款很多。"}]
    check = contextual_terms.check_segment(
        decision, pairs[0]["source"], pairs[0]["target"])
    assert check["status"] == "conflicts"
    assert check["label"] == "不符合"
    assert check["unregistered"] is True
    assert check["severity"] == "informational"

    findings = consistency.findings(_records(), pairs, state)
    assert len(findings) == 1
    finding = findings[0]
    assert finding["severity"] == "informational"
    assert finding["segment_index"] == 0
    assert finding["segment_indexes"] == [0]
    assert finding["reason"] == UNREGISTERED_HINT
    assert finding["observed_targets"] == []
    assert finding.get("target_span") in (None, "")
    assert pairs[0]["target"] not in finding["reason"]
    assert pairs[0]["target"] not in finding["observed_targets"]
    assert pairs[0]["target"] not in (finding.get("target_span") or "")

    glossary = [_entry()]
    compliance = terminology.check_glossary_compliance(
        pairs[0]["source"], pairs[0]["target"], glossary, segment_id=0,
        concept_decisions=state)
    assert compliance
    assert all(item["severity"] == "informational" for item in compliance)
    assert compliance[0]["reason"] == UNREGISTERED_HINT
    assert compliance[0].get("observed_targets") == []
    assert compliance[0].get("target_span") in (None, "")
    conflicts = terminology.detect_glossary_conflicts(
        pairs, glossary, concept_decisions=state)
    assert conflicts
    assert all(item["severity"] == "informational" for item in conflicts)
    assert conflicts[0]["reason"] == UNREGISTERED_HINT
    assert conflicts[0].get("observed_targets") == []
    assert conflicts[0].get("target_span") in (None, "")


def test_unregistered_hint_is_localized_in_all_seven_catalogs():
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for code in ("zh-CN", "en", "es", "ru", "ar", "fr", "de"):
        data = json.loads(
            (root / "folith" / "resources" / "locales" / f"{code}.json")
            .read_text(encoding="utf-8"))
        assert data.get(UNREGISTERED_HINT), code


def test_unclear_context_is_condition_unclear_without_actionable_findings():
    state = _bank_state()
    decision = _card_decision(state)
    pairs = [{"source": "The bank was quiet.", "target": "河岸很安静。",
              "initial_target": "河岸很安静。"}]
    check = contextual_terms.check_segment(
        decision, pairs[0]["source"], pairs[0]["target"])
    assert check["status"] == "unclear"
    assert check["label"] == "条件不明"
    assert check["variant"] is None
    assert consistency.findings(_records(), pairs, state) == []
    glossary = [_entry()]
    assert terminology.check_glossary_compliance(
        pairs[0]["source"], pairs[0]["target"], glossary, segment_id=0,
        concept_decisions=state) == []
    assert terminology.detect_glossary_conflicts(
        pairs, glossary, concept_decisions=state) == []


def test_multiple_contexts_are_condition_unclear():
    state = _bank_state()
    decision = _card_decision(state)
    check = contextual_terms.check_segment(
        decision, "The bank deposit stood near the river.", "银行在河边。")
    assert check["status"] == "unclear"
    assert check["label"] == "条件不明"
    assert set(check["cues"]) == {"deposit", "river"}


def _triage_state(source, target):
    return {
        "qa_triage_enabled": True,
        "pairs": [{"source": source, "target": target,
                   "initial_target": target}],
        "entity_registry": _records(),
        "concept_decisions": _bank_state(),
    }


def _bank_finding(target="银行"):
    return {
        "finding_id": "f-bank", "segment_index": 0,
        "severity": "actionable", "type": "entity_conflict",
        "source": "bank", "preferred_target": target,
        "observed_targets": [target], "detector": "Entity Registry QA",
    }


def test_finding_triage_accepts_contextual_decision_only_on_single_match_and_conforming_target():
    state = _triage_state("The bank deposit was large.", "银行存款很多。")
    finding = _bank_finding()
    result = ft.classify(state, finding)
    assert result["disposition"] == "verified_safe"
    assert result["evidence"][0]["kind"] == "concept_decision"
    assert "银行" in result["evidence"][0]["ref"]
    assert ft.record(state, finding, **result) is not None
    assert ft.disposition_of(state, finding) == "verified_safe"


@pytest.mark.parametrize("source,target", [
    ("The bank was quiet.", "银行很安静。"),                 # no cue
    ("The bank deposit stood near the river.", "银行存款多。"),  # multiple cues
    ("The bank deposit was large.", "河岸很安静。"),          # wrong registered target
    ("The bank deposit was large.", "金融机构很大。"),        # unregistered target
])
def test_finding_triage_rejects_non_single_or_mismatched_contextual_runs(source, target):
    state = _triage_state(source, target)
    finding = _bank_finding()
    assert ft.classify(state, finding)["disposition"] == "human_required"


def test_concept_card_does_not_embed_segment_checks():
    state = _bank_state()
    cards = cc.build_concept_cards(_records(), LEGAL_PAIRS, state)
    card = next(card for card in cards
                if any("bank" in key for key in card["member_keys"]))
    assert "segment_checks" not in card
    assert "contextual_counts" not in card
    checks = cc.contextual_segment_checks(card["decision"], LEGAL_PAIRS)
    assert [item["status"] for item in checks] == ["conforms", "conforms"]
    assert [item["label"] for item in checks] == ["符合", "符合"]
    summary = contextual_terms.summarize_segment_checks(checks)
    assert summary == {"conforms": 2, "conflicts": 0, "unclear": 0}


def test_registered_translations_use_longest_match_on_target():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["agent"], contextual_variants=[
            {"target": "智能体", "context_cues": ["agent"]},
            {"target": "人工智能体", "context_cues": ["artificial intelligence"]},
        ])
    decision = _card_decision(state)
    check = contextual_terms.check_segment(
        decision, "The agent works.", "人工智能体在工作。")
    assert check["status"] == "conflicts"
    assert check["label"] == "不符合"
    assert check["matched_targets"] == ["人工智能体"]
    assert check["variant"] == "智能体"
    assert check["unregistered"] is False


def test_latin_target_matching_does_not_fall_back_to_substring():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["writer"], contextual_variants=[
            {"target": "Ann", "context_cues": ["writer"]},
            {"target": "Anne", "context_cues": ["sister"]},
        ])
    decision = _card_decision(state)
    check = contextual_terms.check_segment(
        decision, "The writer spoke.", "annual report")
    assert check["status"] == "conflicts"
    assert check["label"] == "不符合"
    assert check["unregistered"] is True
    assert check["matched_targets"] == []
    assert check["variant"] == "Ann"


def test_contextual_aliases_removed_and_result_keys_deduplicated():
    from folith import consistency
    for alias in ("segment_status", "segment_statuses",
                  "check_contextual_variants", "evaluate_segments"):
        assert not hasattr(contextual_terms, alias), alias
    assert hasattr(cc, "contextual_segment_checks")
    assert not hasattr(cc, "check_contextual_segments")
    assert callable(consistency.variant_pattern)
    assert not hasattr(consistency, "_pattern")
    state = _bank_state()
    check = contextual_terms.check_segment(
        _card_decision(state), LEGAL_PAIRS[0]["source"],
        LEGAL_PAIRS[0]["target"])
    for duplicate in ("status_label", "display_status", "matched_variant"):
        assert duplicate not in check, duplicate
    assert check["label"] == "符合" and check["variant"] == "银行"
    unified = contextual_terms.check_segment(
        {"preferred_target": "银行", "keep_variants": False}, "x", "银行")
    assert unified["status"] == "unclear"
    assert unified["registered_targets"] == []


def test_contextual_card_build_cost_stays_within_budget():
    import time
    records = []
    pairs = []
    for index in range(20):
        source = f"term{index}"
        records.append({
            "id": f"rec-{index}", "source_form": source, "aliases": [],
            "preferred_target": "", "accepted_variants": [],
            "status": "reviewed", "provenance": "generated_observation",
            "observations": [
                {"target": f"甲{index}", "segment_id": index * 2},
                {"target": f"乙{index}", "segment_id": index * 2 + 1},
            ],
            "occurrences": [index * 2, index * 2 + 1],
        })
        pairs.append({"source": f"{source} first", "target": f"甲{index}"})
        pairs.append({"source": f"{source} second", "target": f"乙{index}"})
    while len(pairs) < 5000:
        pairs.append({"source": f"filler {len(pairs)}", "target": "填充"})
    decisions = {}
    for index in range(20):
        cc.record_concept_decision(
            decisions, member_keys=[f"term{index}"],
            contextual_variants=[
                {"target": f"甲{index}", "context_cues": ["first"]},
                {"target": f"乙{index}", "context_cues": ["second"]},
            ])
    baseline_start = time.perf_counter()
    baseline_cards = cc.build_concept_cards(records, pairs)
    baseline = time.perf_counter() - baseline_start
    contextual_start = time.perf_counter()
    contextual_cards = cc.build_concept_cards(records, pairs, decisions)
    contextual = time.perf_counter() - contextual_start
    assert len(baseline_cards) == 20 and len(contextual_cards) == 20
    assert contextual <= baseline * 1.5 + 0.02, (baseline, contextual)


def test_unified_target_concept_behavior_is_unchanged():
    state = {}
    cc.record_concept_decision(state, member_keys=["bank"],
                               preferred_target="银行")
    pairs = [{"source": "The river bank was quiet.",
              "target": "河岸很安静。", "initial_target": "河岸很安静。"}]
    result = consistency.findings(_records(), pairs, state)
    assert result and result[0]["severity"] == "actionable"
    glossary = [_entry()]
    assert terminology.check_glossary_compliance(
        pairs[0]["source"], pairs[0]["target"], glossary, segment_id=0,
        concept_decisions=state)


def _bank_decision_with_exception(exceptions):
    state = {}
    cc.record_concept_decision(
        state, member_keys=["bank"], contextual_variants=VARIANTS,
        exceptions=exceptions)
    return state


def test_consistency_honors_segment_exception_in_contextual_split():
    decision = _bank_decision_with_exception([
        {"scope": "segment:0", "target": "钱庄"}])
    pairs = [{"source": "The bank deposit was large.",
              "target": "钱庄存款很多。"}]
    assert consistency.findings(_records(), pairs, decision) == []
    conflict_pairs = [{"source": "The bank deposit was large.",
                       "target": "河岸存款很多。"}]
    findings = consistency.findings(_records(), conflict_pairs, decision)
    assert len(findings) == 1
    assert findings[0]["preferred_target"] == "钱庄"
    assert findings[0]["segment_index"] == 0


def test_consistency_honors_section_exception_in_contextual_split():
    decision = _bank_decision_with_exception([
        {"scope": "section:s1", "target": "钱庄"}])
    profile = {"sections": [
        {"section_id": "s1", "start_segment": 0, "end_segment": 1}]}
    pairs = [{"source": "The bank deposit was large.",
              "target": "钱庄存款很多。"}]
    assert consistency.findings(
        _records(), pairs, decision, document_profile=profile) == []


def test_triage_contextual_evidence_honors_segment_and_section_exceptions():
    profile = {"sections": [
        {"section_id": "s1", "start_segment": 0, "end_segment": 0}]}
    for exception in ({"scope": "segment:0", "target": "河岸"},
                      {"scope": "section:s1", "target": "河岸"}):
        state = _triage_state("The bank deposit was large.",
                              "河岸存款很多。")
        state["document_profile"] = profile
        state["concept_decisions"] = _bank_decision_with_exception([exception])
        result = ft.classify(state, _bank_finding("河岸"))
        assert result["disposition"] == "verified_safe", exception
        assert result["evidence"][0]["kind"] == "concept_decision"
