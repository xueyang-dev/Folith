"""Regression tests for cross-segment reordering, initials, and bibliography checks."""
from __future__ import annotations

import pytest

import core
from folith import copy_through, delivery
from folith.engine import delivery_state
from folith.engine.glossary_checks import (
    cross_segment_reordering_evidence,
    document_length_ratio_baseline,
)


def _baseline_pairs(count: int = 12) -> list[tuple[str, str]]:
    """Synthetic EN->ZH peer pairs with a ~0.30 target/source ratio."""
    src = (
        "The committee reviewed the quarterly findings carefully and discussed "
        "every proposed revision with representatives from each regional office."
    )  # 143 chars
    tgt = "委员会仔细审查了季度调查结果，并与各地区代表逐一讨论了拟议修改。"  # 31 chars (0.217)
    # Use a ~0.30 pair: 100 chars -> 30 chars.
    src_30 = "The committee reviewed every quarterly report and discussed all proposed revisions with local teams."
    tgt_30 = "委员会审查了每份季度报告，并与地方团队讨论了所有拟议修改方案"
    return [(src_30, tgt_30) for _ in range(count)]


def test_cross_segment_reordering_downgrades_to_actionable_with_evidence():
    peers = _baseline_pairs()
    prev_src = (
        "The same officials who pushed yesterday for fewer regulations to free "
        "capital and flexible hiring now strongly demand stricter rules to hide "
        "the harmful public"
    )
    prev_tgt = (
        "昨天还在推动减少管制、放开资本与灵活雇佣的同一批官员，"
        "如今却强烈要求更严格的规则，以掩盖就业条件恶化和公共保护退步所带来的有害公共"
    )
    cur_src = (
        "impacts of worsening employment terms and eroding public protection "
        "across vulnerable districts of the metropolitan region."
    )
    cur_tgt = "后果——这些后果落在脆弱城区。"

    sources = [s for s, _ in peers] + [prev_src, cur_src]
    targets = [t for _, t in peers] + [prev_tgt, cur_tgt]
    idx = len(sources) - 1

    baseline = document_length_ratio_baseline(sources, targets)
    assert baseline is not None
    evidence = cross_segment_reordering_evidence(sources, targets, idx, doc_median_ratio=baseline)
    assert evidence is not None and evidence["direction"] == "previous"

    findings = core.check_translation_batch(sources, targets, [], "简体中文")
    cur_completeness = [f for f in findings if f["segment_index"] == idx and f["category"] == "completeness"]
    assert len(cur_completeness) == 1
    assert cur_completeness[0]["severity"] == "actionable"
    assert cur_completeness[0]["kind"] == "cross_segment_reordering"
    assert "连读" in cur_completeness[0]["reason"]

    # Zero-write task status helper agrees with the gate.
    state = {
        "p2_done": True,
        "target_lang": "简体中文",
        "pairs": [{"source": s, "target": t} for s, t in zip(sources, targets)],
        "findings": [{
            "segment_index": idx, "segment_id": idx, "type": "check",
            "severity": "blocking", "category": "completeness",
            "summary": "译文疑似遗漏或被截断", "detector": "Deterministic QA",
            "resolved": True,
        }],
    }
    assert delivery_state._resolved_deterministic_blocker_still_fails(state) is False


@pytest.mark.parametrize("case", [
    "closed_previous_sentence",
    "normal_ratio_previous_sentence",
    "closed_previous_target",
    "huge_neighbor_dilution",
    "empty_target",
])
def test_real_truncations_remain_blocking(case):
    peers = _baseline_pairs()
    cur_src = (
        "impacts of worsening employment terms and eroding public protection "
        "across vulnerable districts of the metropolitan region."
    )
    cur_tgt = "后果。"
    if case == "closed_previous_sentence":
        prev_src = "The committee reviewed the report carefully and approved the proposal yesterday."
        prev_tgt = "委员会仔细审查了这份报告，并于昨天正式批准了相关改革方案和配套措施安排，要求各部门抓紧落实"
    elif case == "normal_ratio_previous_sentence":
        prev_src = (
            "The same officials who pushed yesterday for fewer regulations to free "
            "capital and flexible hiring now strongly demand stricter rules to hide "
            "the harmful public"
        )
        prev_tgt = "昨天推动放松管制的官员如今又强烈要求更严格的规则，以掩盖有害公共"  # normal/low ratio
    elif case == "closed_previous_target":
        prev_src = (
            "The same officials who pushed yesterday for fewer regulations to free "
            "capital and flexible hiring now strongly demand stricter rules to hide "
            "the harmful public"
        )
        prev_tgt = (
            "昨天还在推动减少管制、放开资本与灵活雇佣的同一批官员，"
            "如今却强烈要求更严格的规则，以掩盖就业条件恶化和公共保护退步所带来的有害公共。"
        )
    elif case == "huge_neighbor_dilution":
        prev_src = (
            "The committee spent several months reviewing every section of the draft "
            "proposal, interviewing stakeholders across multiple cities, comparing "
            "historical budgets from the past decade, drafting detailed impact memos "
            "for each regional office, revising the timetable twice after public "
            "comments arrived, and publishing a long preliminary summary highlighting "
            "the harmful public"
        )
        prev_tgt = (
            "委员会花了数月时间审查草案的每一部分，访谈了多个城市的利益相关方，"
            "比较了过去十年的历史预算，为每个地区办公室起草了详细的影响备忘录，"
            "在收到公众意见后两次修订时间表，并发布了一份较长的初步摘要，重点指出有害公共"
            "问题及潜在风险隐患所在之处"  # ~0.34, below 1.25 * 0.30 = 0.375
        )
    else:
        prev_src = "The officials demanded stricter rules to hide the harmful public"
        prev_tgt = "官员们强烈要求制定更加严格的规则，以掩盖那些日益严重的有害公共"
        cur_tgt = ""

    sources = [s for s, _ in peers] + [prev_src, cur_src]
    targets = [t for _, t in peers] + [prev_tgt, cur_tgt]
    idx = len(sources) - 1
    findings = core.check_translation_batch(sources, targets, [], "简体中文")
    blocking = [f for f in findings if f["segment_index"] == idx and f["severity"] == "blocking"]
    assert blocking, f"case {case} must stay blocking"


@pytest.mark.parametrize("initials,next_src", [
    ("14 A.B.", "Smith (1967) Collected Essays."),
    ("6 C.D.", "Miller, op cit., p. 12."),
    ("1 E.F.G.", "van Dijk (1998) Ideology."),
    ("J.-P.", "Sartre (1943) L'Etre."),
])
def test_split_author_initials_are_informational_and_not_copy_through_blocked(initials, next_src):
    pair = {"source": initials, "target": initials}
    assert copy_through.is_copy_through_pair(pair, "简体中文", next_source=next_src) is False
    findings = core.check_translation_batch([initials, next_src], [initials, "译文。"], [], "简体中文")
    seg0 = [f for f in findings if f["segment_index"] == 0]
    assert seg0 and seg0[0]["severity"] == "informational"
    assert seg0[0]["kind"] == "author_initials_kept"

    # A persisted blind_followup actionable finding must not be promoted to blocking either.
    state = {
        "p2_done": True,
        "target_lang": "简体中文",
        "pairs": [pair, {"source": next_src, "target": "译文。"}],
        "findings": [{
            "segment_index": 0, "severity": "actionable",
            "category": "translation_completion", "type": "blind_followup",
            "status": "open", "reason": "需确认是否为作者姓名首字母",
        }] + seg0,
    }
    assert delivery.unresolved_blocking(state) == []


@pytest.mark.parametrize("token,next_src", [
    ("6 A.M.", "Morning train arrived early."),
    ("8 P.M.", "Evening session opened."),
    ("10 U.S.", "Congress passed the bill."),
    ("14 A.B.", "is a lowercase fragment."),
    ("14 A.B.", "The report begins here."),
    ("14 A.B.", ""),
    ("14 A.", "Smith (1967) Essays."),
])
def test_ambiguous_or_non_name_initials_still_block(token, next_src):
    pair = {"source": token, "target": token}
    assert copy_through.is_copy_through_pair(pair, "简体中文", next_source=next_src) is True
    pairs = [pair] + ([{"source": next_src, "target": "译文。"}] if next_src else [])
    state = {
        "p2_done": True,
        "target_lang": "简体中文",
        "pairs": pairs,
        "findings": [{
            "segment_index": 0, "severity": "actionable",
            "category": "translation_completion", "status": "open",
            "reason": "译文与源段完全相同",
        }],
    }
    blockers = delivery.unresolved_blocking(state)
    assert blockers and blockers[0].get("delivery_blocker") == "copy_through"


def test_bibliography_entries_stay_blocking_with_clear_basis_until_preserved():
    bib = "3 W. Harlow (1925) Harbour Building in England towards the End of the Eighteenth"
    prose = "Smith (2020) argued that deregulation increased insecurity."
    assert copy_through.looks_like_bibliography_entry(bib) is True
    assert copy_through.looks_like_bibliography_entry(prose) is False

    findings = core.check_translation_batch([bib, prose], [bib, prose], [], "简体中文")
    bib_comp = [f for f in findings if f["segment_index"] == 0 and f["category"] == "translation_completion"][0]
    prose_comp = [f for f in findings if f["segment_index"] == 1 and f["category"] == "translation_completion"][0]
    assert bib_comp["kind"] == "bibliography_copy_through"
    assert prose_comp.get("kind") is None

    state = {
        "p2_done": True,
        "target_lang": "简体中文",
        "pairs": [{"source": bib, "target": bib}, {"source": prose, "target": prose}],
        "findings": findings,
    }
    assert delivery.finding_context(state, bib_comp)["bibliography_candidate"] is True
    assert delivery.finding_context(state, prose_comp)["bibliography_candidate"] is False

    blockers = delivery.unresolved_blocking(state)
    assert {b["segment_index"] for b in blockers} == {0, 1}

    # Explicit human "preserved" clears the bibliography entry only.
    bib_ids = [delivery.finding_id(b) for b in blockers if b["segment_index"] == 0]
    delivery.mark_findings(state, bib_ids, "preserved", note="按书目体例保留原文", actor="user")
    remaining = delivery.unresolved_blocking(state)
    assert {b["segment_index"] for b in remaining} == {1}


def test_true_batch_shift_review_blocker_remains_blocking():
    state = {
        "p2_done": True,
        "target_lang": "简体中文",
        "pairs": [{
            "source": "9 P. Marsh (1968) Sailors and Rigging.",
            "target": "9 P. Marsh (1968) Sailors and Rigging. 2. London: Quay Press p.78.",
        }],
        "findings": [{
            "segment_index": 0, "type": "review", "severity": "blocking",
            "category": "semantic_accuracy", "status": "open",
            "summary": "本批译文整体错位并重复",
        }],
    }
    blockers = delivery.unresolved_blocking(state)
    assert len(blockers) == 1 and blockers[0]["type"] == "review"
