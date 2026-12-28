"""Offline regression tests for independent review gating, prompt protocol,
failure isolation, five-way outcome tracking, and stale-finding visibility.

All text samples below are original, compact synthetic EN->ZH sentences that
model general linguistic error mechanisms (no copyrighted excerpts and no
task- or book-specific rules).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import models as _models  # noqa: E402
from folith import review_gate as _gate  # noqa: E402
from folith import segment_risk as _risk  # noqa: E402
from folith import translation_evidence as _evidence  # noqa: E402
from folith.engine import delivery_state as _delivery_state  # noqa: E402

TRANSLATOR_MARKER = "专业翻译人员"
REVIEW_MARKER = "独立的翻译审校专家"
KNOWLEDGE_MARKER = "翻译流知识抽取器"


# --------------------------------------------------------------------------- #
# 1. General semantic risk gating: positive (bad) vs negative (correct) pairs
# --------------------------------------------------------------------------- #

BILINGUAL_MISMATCH_CASES = [
    # (case_id, expected_reason, source, bad_target, good_target, prev_source)
    (
        "agent_passive_by_locative",
        "agent_patient_role",
        "The plight of the excluded by the wealthy grows worse over time.",
        "被排斥者在富裕阶层中的处境随时间推移愈发艰难。",
        "被富裕阶层排斥的人处境随时间推移愈发艰难。",
        "",
    ),
    (
        "agent_exempt_possessive_role",
        "agent_patient_role",
        "Once labelled unreliable, they are exempt from our moral obligation.",
        "一旦被贴上不可靠的标签，他们就被免除了我们的道德义务。",
        "一旦被贴上不可靠的标签，我们也就不再对他们负有道德义务。",
        "",
    ),
    (
        "agent_bilateral_payer_switch",
        "agent_patient_role",
        "We agreed with the sailing club to pay them a third and we bought the sails.",
        "我们与帆船社约定，由我们给他们三分之一，船帆由我们购买。",
        "我们与帆船社约定，由帆船社付给他们三分之一，船帆由我们购买。",
        "",
    ),
    (
        "logic_grounds_of_naming",
        "logic_relation",
        "Applicants are rejected on the grounds of being what the committee terms unsuitable.",
        "申请人因被委员会称为不合适而遭到拒绝。",
        "申请人遭到拒绝，是因为他们属于委员会所说的“不合适”者。",
        "",
    ),
    (
        "logic_paren_if_not_negated",
        "logic_relation",
        "Many viewed the official as a reformer (if not a radical critic of the plan).",
        "许多人把这位官员看作改革者（甚至不是该计划的激进批评者）。",
        "许多人把这位官员看作改革者（即便算不上该计划的激进批评者，至少也是如此）。",
        "",
    ),
    (
        "logic_either_or_universal",
        "logic_relation",
        "During testing, the device fails to respond, mechanically or electrically.",
        "在测试过程中，该设备无论在机械上还是在电气上都失去响应。",
        "在测试过程中，该设备或在机械上，或在电气上，失去响应。",
        "",
    ),
    (
        "logic_ironic_all_the_worse",
        "logic_relation",
        "If the facts contradicted the blueprint, all the worse for the facts.",
        "如果事实与蓝图不符，那么事实就更加糟糕。",
        "如果事实与蓝图不符，那就只好怪事实了。",
        "",
    ),
    (
        "negation_without_any_as_to",
        "negation_scope",
        "The crew endured long shifts without any illusion as to their lasting value.",
        "船员们忍受着漫长的轮班，对其具有持久的价值毫无幻想。",
        "船员们忍受着漫长的轮班，并不幻想这有什么持久价值。",
        "",
    ),
    (
        "negation_against_all_quant",
        "negation_scope",
        "The coalition still chose, against all imaginable resistance, to halt the treaty.",
        "联盟仍然不顾一切可想象的顺风，选择中止该条约。",
        "联盟尽管面临种种难以想象的阻力，仍然选择中止该条约。",
        "",
    ),
    (
        "missing_core_broken_contrast",
        "missing_core_component",
        "These narrow grants tend to attract the weakest, rather than the strongest, candidates.",
        "这些狭隘的资助往往吸引的是而非最优秀的候选人。",
        "这些狭隘的资助往往吸引最弱而非最优秀的候选人。",
        "",
    ),
    (
        "coref_ungrounded_another",
        "coreference_attachment",
        "That trait gives one advantage to a community facing doubt, and a duty to a community facing fear.",
        "这一特征为一个面对怀疑的社群带来优势，并为另一个面对恐惧的社群带来责任。",
        "这一特征为一个面对怀疑的社群带来优势，并为这个面对恐惧的社群带来责任。",
        "",
    ),
    (
        "polysemy_nonlegal_case_an",
        "polysemy_context",
        "In Harper's case, the delay resulted from outdated scheduling rules.",
        "在哈珀案中，延误源于过时的排班规则。",
        "在哈珀看来，延误源于过时的排班规则。",
        "",
    ),
]


@pytest.mark.parametrize(
    "case_id,expected_reason,source,bad_target,good_target,prev_source",
    BILINGUAL_MISMATCH_CASES,
)
def test_bilingual_mismatch_fires_on_flawed_target_and_stays_quiet_on_good_target(
    case_id: str,
    expected_reason: str,
    source: str,
    bad_target: str,
    good_target: str,
    prev_source: str,
):
    bad_reasons = _gate.semantic_risk_reasons(
        {"source": source, "target": bad_target, "from_tm": False},
        previous_source=prev_source,
    )
    assert expected_reason in bad_reasons, f"{case_id}: {bad_reasons}"

    # Verify the bilingual check does NOT fire on the corrected negative sample.
    good_bilingual = [
        code for code, pred in _gate._BILINGUAL_SEMANTIC_RULES
        if pred(source, good_target, prev_source)
    ]
    assert expected_reason not in good_bilingual, (
        f"{case_id} false positive on good target: {good_bilingual}"
    )


STRUCTURAL_ROUTING_CASES = [
    (
        "comparison_dual_adj",
        "comparison_direction",
        "What the volunteers give up is as unsettling as their results are inspiring.",
        "志愿者的收获有多令人振奋，他们付出的代价就有多令人不安。",
        "",
    ),
    (
        "comparison_superlative_rather_than",
        "comparison_direction",
        "Targeted vouchers often retain the worst rather than the best suppliers.",
        "定向补贴往往留住最差而非最优秀的供应商。",
        "",
    ),
    (
        "negation_far_from_gerund",
        "negation_scope",
        "As the auditor showed, far from lowering barriers, several firms raised fees.",
        "正如审计员所显示的，几家公司非但没有降低门槛，反而提高了费用。",
        "",
    ),
    (
        "coref_nonrestrictive_described",
        "coreference_attachment",
        "She mocked the plan as another fashion in cooking, often described unkindly as a circus.",
        "她嘲笑这一方案是烹饪界的又一阵风潮，而烹饪界常被刻薄地称为马戏。",
        "",
    ),
    (
        "coref_interpolated_binary_mod",
        "coreference_attachment",
        "The hesitation, real or imagined, of local staff did not slow the rollout.",
        "当地员工的不情愿——无论确有其事还是出于臆测——并未拖慢推行。",
        "",
    ),
    (
        "coref_paren_participial_pronoun",
        "coreference_attachment",
        "Clearing old docks for new warehouses (turning them into transit hubs) took two years.",
        "清理旧码头以建新仓库（把这些场地改造成转运枢纽）花了两年时间。",
        "",
    ),
    (
        "coref_prep_which",
        "coreference_attachment",
        "Passes grant access to rooms the presence in which keeps visitors engaged.",
        "通行证可进入那些身处其中便能保持专注的房间。",
        "",
    ),
    (
        "cross_seg_dangling_end",
        "cross_segment_dependency",
        "The commission sought to insulate fragile regions through their separation from the",
        "委员会试图在空间上把脆弱地区同",
        "",
    ),
    (
        "cross_seg_lowercase_continuation",
        "cross_segment_dependency",
        "through your career without trying to cling to every habit formed along the way.",
        "贯穿你的职业生涯，而不试图固守沿途养成的每个习惯。",
        "These roles are temporary visitors passing",
    ),
]


@pytest.mark.parametrize(
    "case_id,expected_reason,source,target,prev_source",
    STRUCTURAL_ROUTING_CASES,
)
def test_structural_routing_signals_trigger_review_without_claiming_error(
    case_id: str,
    expected_reason: str,
    source: str,
    target: str,
    prev_source: str,
):
    reasons = _gate.semantic_risk_reasons(
        {"source": source, "target": target, "from_tm": False},
        previous_source=prev_source,
    )
    assert expected_reason in reasons, f"{case_id}: {reasons}"


def test_clean_ordinary_sentences_and_tm_and_non_zh_targets_stay_unflagged():
    ordinary = [
        ("The archive keeps annual reports from every regional office.",
         "档案馆保存各地办事处的年度报告。"),
        ("Teams updated the catalog after the autumn inventory ended.",
         "秋季盘点结束后，各团队更新了目录。"),
        ("In the court's case, the appeal was dismissed after the hearing.",
         "就本案而言，上诉在听证后被驳回。"),
        ("This adds another option to the menu.",
         "这为菜单增加了另一个选项。"),
    ]
    for source, target in ordinary:
        assert _gate.semantic_risk_reasons({"source": source, "target": target}) == []

    # Reviewed TM bypass and non-Chinese target guard remain intact.
    assert _gate.semantic_risk_reasons({
        "source": "The hesitation, real or imagined, of staff persisted.",
        "target": "无论真心还是假意。",
        "from_tm": True,
    }) == []
    assert _gate.semantic_risk_reasons({
        "source": "The hesitation, real or imagined, of staff persisted.",
        "target": "Die Zurückhaltung blieb bestehen.",
        "from_tm": False,
    }) == []


def test_batch_signals_include_semantic_risk_and_reason_codes():
    signals = _gate.batch_signals_from_context(
        batch_pairs=[{
            "source": "What they lose is as stark as the promise is bold.",
            "target": "他们失去的与承诺一样大胆，也一样严峻。",
            "from_tm": False,
        }],
        segment_ids=[10],
    )
    assert signals["semantic_risk"] is True
    assert "comparison_direction" in signals["semantic_risk_reasons"]
    run_review, reason = _gate.should_run_independent_review(signals)
    assert run_review is True
    assert "semantic role" in reason


def test_document_known_residual_gaps_are_not_hardcoded():
    """Verify we did not overfit book-specific vocabulary or idioms."""
    for source, target in [
        ("The agency replaced the old means test with a flat stipend.",
         "该机构用统一津贴取代了旧的手段检验。"),
        ("That old manual had outlived its purpose by the end of the decade.",
         "到那十年末，那本旧手册已经超越了其自身的目的。"),
        ("The policy goes local this spring.",
         "这项政策今年春天沦为地方。"),
    ]:
        assert _gate.semantic_risk_reasons({"source": source, "target": target}) == []


# --------------------------------------------------------------------------- #
# 2. Review prompt protocol and structured failure taxonomy
# --------------------------------------------------------------------------- #

def _dummy_index() -> _evidence.TranslationEvidenceIndex:
    return _evidence.TranslationEvidenceIndex(["Src one.", "Src two."], [], [])


def test_review_prompt_requires_semantic_verification_and_avoids_round0_ref_trap():
    captured: Dict[str, str] = {}

    def fake_llm(_p, _k, _m, system, user, temperature=0.2):
        captured["system"] = system
        captured["user"] = user
        return json.dumps({"findings": [], "evidence_requests": []}, ensure_ascii=False)

    findings, failed, trace = _evidence.review_translation_batch_with_evidence(
        ["Source sentence."], ["源句译文。"], "", "", "简体中文",
        "Mock", "k", "m", _dummy_index(), call_llm=fake_llm, segment_ids=[0],
    )
    assert not failed and findings == [] and trace["decision"] == "clean"
    system = captured["system"]
    assert _evidence.SEMANTIC_FIDELITY_REVIEW_RULE in system
    assert _evidence.CROSS_SEGMENT_REVIEW_RULE in system
    assert _evidence.LIST_MARKER_REVIEW_RULE in system
    # Round-0 example must not tempt models to emit nonexistent evidence refs.
    assert '"evidence_refs": []' in system
    assert '"evidence_refs": ["E1"]' not in system


@pytest.mark.parametrize(
    "response,expected_kind",
    [
        ("not json at all", "non_json_response"),
        (json.dumps({"findings": "oops", "evidence_requests": []}), "invalid_findings_schema"),
        (json.dumps({"findings": [{"segment_id": 999, "severity": "actionable", "reason": "x"}],
                     "evidence_requests": []}), "invalid_segment_id"),
        (json.dumps({"findings": [{"segment_id": 0, "severity": "warning", "reason": "x"}],
                     "evidence_requests": []}), "invalid_findings_schema"),
        (json.dumps({"findings": [{"segment_id": 0, "severity": "actionable", "reason": "x",
                                   "evidence_refs": ["E1"]}],
                     "evidence_requests": []}), "invalid_evidence_refs"),
        (json.dumps({"findings": [{"segment_id": 0, "severity": "actionable",
                                   "summary": "s", "explanation": "e", "recommendation": ""}],
                     "evidence_requests": []}), "invalid_diagnostics"),
        (json.dumps({"findings": [], "evidence_requests": "bad"}), "invalid_evidence_requests"),
    ],
)
def test_review_failure_taxonomy_classifies_every_protocol_error(
    response: str, expected_kind: str
):
    findings, failed, trace = _evidence.review_translation_batch_with_evidence(
        ["Source sentence."], ["源句译文。"], "", "", "简体中文",
        "Mock", "k", "m", _dummy_index(),
        call_llm=lambda *a, **k: response, segment_ids=[0],
    )
    assert failed is True and findings == []
    assert trace["decision"] == "failed"
    assert trace["failure_kind"] == expected_kind
    assert trace["completion_receipt"]["failure_kind"] == expected_kind


def test_review_failure_taxonomy_classifies_transport_and_round_exhaustion():
    def boom(*_a, **_k):
        raise RuntimeError("mock upstream timeout")

    _, failed, trace = _evidence.review_translation_batch_with_evidence(
        ["Source."], ["译文。"], "", "", "简体中文",
        "Mock", "k", "m", _dummy_index(), call_llm=boom, segment_ids=[0],
    )
    assert failed is True and trace["failure_kind"] == "transport_error"

    def always_request(*_a, **_k):
        return json.dumps({
            "findings": [],
            "evidence_requests": [{"tool": "get_segment", "arguments": {"segment_id": 0}}],
        })

    _, failed2, trace2 = _evidence.review_translation_batch_with_evidence(
        ["Source."], ["译文。"], "", "", "简体中文",
        "Mock", "k", "m", _dummy_index(), call_llm=always_request, segment_ids=[0],
    )
    assert failed2 is True and trace2["failure_kind"] == "evidence_round_exhausted"


def test_review_failure_taxonomy_classifies_input_guards():
    _, failed, trace = _evidence.review_translation_batch_with_evidence(
        ["A.", "B."], ["甲。"], "", "", "简体中文",
        "Mock", "k", "m", _dummy_index(), call_llm=lambda *a, **k: "{}", segment_ids=[0, 1],
    )
    assert failed is True and trace["failure_kind"] == "length_mismatch"


# --------------------------------------------------------------------------- #
# 3. Bounded batch failure isolation in sequential & overlap pipelines
# --------------------------------------------------------------------------- #

def _batch_ids_from_prompt(user_prompt: str) -> List[int]:
    ids = []
    for line in (user_prompt or "").splitlines():
        if line.startswith("segment_id:"):
            ids.append(int(line.split(":", 1)[1].strip()))
    return ids


@pytest.mark.parametrize("overlap", [False, True])
def test_schema_failure_splits_batch_and_isolates_failing_half(
    tmp_path: Path, overlap: bool
):
    core.OUTPUT_DIR = tmp_path
    paras = [
        "First sentence documents the morning shift.",
        "Second sentence documents the noon shift.",
        "Third sentence documents the evening shift.",
        "Fourth sentence documents the night shift.",
    ]
    targets = [
        "第一句记录早班情况。",
        "第二句记录午班情况。",
        "第三句记录晚班情况。",
        "第四句记录夜班情况。",
    ]
    review_calls: List[List[int]] = []

    def llm(_p, _k, _m, system, user, **_kw):
        system = system or ""
        if REVIEW_MARKER in system:
            ids = _batch_ids_from_prompt(user)
            review_calls.append(ids)
            if len(ids) == 4:
                # Bad evidence_refs on the full 4-segment batch triggers split retry.
                return json.dumps({
                    "findings": [{
                        "segment_id": ids[2], "severity": "actionable",
                        "reason": "oops", "evidence_refs": ["E9"],
                    }],
                    "evidence_requests": [],
                })
            if 2 in ids:
                return "not valid json"
            return json.dumps({"findings": [], "evidence_requests": []})
        if KNOWLEDGE_MARKER in system:
            return "[]"
        if TRANSLATOR_MARKER in system:
            return json.dumps(targets, ensure_ascii=False)
        return "[]"

    state = core.new_job_state("isolation.txt")
    state["paras"] = list(paras)
    state["target_lang"] = "简体中文"
    state["review_mode"] = _gate.REVIEW_MODE_ALWAYS
    state["glossary_frozen"] = {
        "entries": [],
        "glossary_hash": _models.glossary_hash([]),
    }
    state["pipeline_config"] = {"review_overlap": overlap, "max_review_in_flight": 2}
    old_call = core.call_llm
    core.call_llm = llm
    try:
        result = core.translate_stage(
            state, f"iso-{overlap}", [], "Mock", "k", "m", "简体中文", "",
            enable_review=True, use_tm=False, batch_size=4, max_batch_chars=10000,
            translation_concurrency=1, review_overlap=overlap,
            review_mode=_gate.REVIEW_MODE_ALWAYS,
        )
    finally:
        core.call_llm = old_call

    assert review_calls[0] == [0, 1, 2, 3]
    assert [0, 1] in review_calls and [2, 3] in review_calls
    assert review_calls[-2:] == [[2], [3]]
    statuses = [p["review_status"] for p in result["pairs"]]
    assert statuses == ["reviewed_clean", "reviewed_clean", "review_failed", "reviewed_clean"]
    assert [p["reviewed"] for p in result["pairs"]] == [True, True, False, True]
    assert result["review_stats"]["review_failed"] == 1
    assert result["review_stats"]["review_failed_segments"] == 1
    assert result["review_stats"]["review_failure_reasons"] == {"non_json_response": 1}
    assert any(e.get("phase") == "formal_review_split_parent"
               and e.get("failure_kind") == "invalid_evidence_refs"
               for e in result["review_evidence"])
    readiness = _evidence.translation_review_readiness(result)
    assert readiness["ready"] is False
    assert readiness["failed_segment_ids"] == [2]
    assert readiness["current_segment_ids"] == [0, 1, 3]


def test_transport_error_does_not_split_batch(tmp_path: Path):
    core.OUTPUT_DIR = tmp_path
    review_calls: List[List[int]] = []

    def llm(_p, _k, _m, system, user, **_kw):
        if REVIEW_MARKER in (system or ""):
            review_calls.append(_batch_ids_from_prompt(user))
            raise RuntimeError("transient network error")
        if KNOWLEDGE_MARKER in (system or ""):
            return "[]"
        if TRANSLATOR_MARKER in (system or ""):
            return json.dumps(["第一句。", "第二句。", "第三句。", "第四句。"], ensure_ascii=False)
        return "[]"

    state = core.new_job_state("transport.txt")
    state["paras"] = ["One.", "Two.", "Three.", "Four."]
    state["target_lang"] = "简体中文"
    state["review_mode"] = _gate.REVIEW_MODE_ALWAYS
    old_call = core.call_llm
    core.call_llm = llm
    try:
        result = core.translate_stage(
            state, "transport-no-split", [], "Mock", "k", "m", "简体中文", "",
            enable_review=True, use_tm=False, batch_size=4, max_batch_chars=10000,
            translation_concurrency=1, review_mode=_gate.REVIEW_MODE_ALWAYS,
        )
    finally:
        core.call_llm = old_call

    assert review_calls == [[0, 1, 2, 3]]
    assert result["review_stats"]["review_failed"] == 1
    assert result["review_stats"]["review_failed_segments"] == 4
    assert result["review_stats"]["review_failure_reasons"] == {"transport_error": 1}


# --------------------------------------------------------------------------- #
# 4. Five-way outcome classification, stale findings, and delivery honesty
# --------------------------------------------------------------------------- #

def test_five_way_outcomes_and_stale_finding_visibility():
    def _event(eid: str, sids: List[int], *, decision: str = "clean",
               freshness: str = "current", status: str = "completed") -> Dict[str, Any]:
        return {
            "phase": "risk_selective_skip" if decision == "skipped_low_risk" else "formal_review",
            "review_scope": "current_translation",
            "review_event_id": eid,
            "segment_ids": sids,
            "freshness_status": freshness,
            "stale_segment_ids": sids if freshness == "stale" else [],
            "decision": decision,
            "skip_reason": "clean_deterministic" if decision == "skipped_low_risk" else "",
            "completion_receipt": {
                "status": status,
                "reviewed_segment_ids": sids if status == "completed" else [],
            },
        }

    state = {
        "p2_done": True,
        "report_enabled": False,
        "translation_core_review_required": True,
        "review_mode": "risk_selective",
        "source_quality_gate": {"flags": [{"segment_index": 6}]},
        "pairs": [
            {"source": "S0.", "target": "译0。", "review_status": "skipped_low_risk"},
            {"source": "S1.", "target": "译1。", "review_status": "reviewed_clean", "reviewed": True},
            {"source": "S2.", "target": "译2。", "review_status": "review_failed"},
            {"source": "S3.", "target": "译3。", "review_status": "reviewed_with_findings"},
            {"source": "S4.", "target": "译4。", "review_status": "reviewed_with_findings"},
            {"source": "S5.", "target": "译5。", "review_status": "not_reviewed"},
            {"source": "?", "target": "", "review_status": "source_review_required"},
        ],
        "review_evidence": [
            _event("ev-skip", [0], decision="skipped_low_risk", status="skipped_low_risk"),
            _event("ev-clean", [1], decision="clean", status="completed"),
            _event("ev-fail", [2], decision="failed", status="failed"),
            _event("ev-open", [3], decision="findings", status="completed"),
            _event("ev-stale", [4], decision="findings", freshness="stale", status="completed"),
        ],
        "findings": [
            {
                "finding_id": "f-open", "segment_id": 3, "segment_index": 3,
                "type": "review", "severity": "actionable", "status": "open",
                "review_event_id": "ev-open", "reason": "semantic mismatch",
            },
            {
                "finding_id": "f-stale", "segment_id": 4, "segment_index": 4,
                "type": "review", "severity": "actionable", "status": "stale",
                "review_event_id": "ev-stale", "reason": "stale but unresolved",
            },
            {
                "finding_id": "f-superseded", "segment_id": 1, "segment_index": 1,
                "type": "review", "severity": "actionable", "status": "stale",
                "superseded_by_review_event_id": "ev-clean",
                "review_event_id": "ev-old", "reason": "replaced by newer review",
            },
        ],
    }

    outcomes = _evidence.classify_segment_review_outcomes(state)
    assert outcomes == {
        0: "skipped_low_risk",
        1: "reviewed_clean",
        2: "review_failed",
        3: "reviewed_with_open_findings",
        4: "stale_with_unresolved_findings",
        5: "missing_review",
        6: "source_review_required",
    }

    readiness = _evidence.translation_review_readiness(state)
    assert readiness["ready"] is False
    assert readiness["open_review_finding_ids"] == ["f-open"]
    assert readiness["stale_unresolved_finding_ids"] == ["f-stale"]
    assert readiness["outcome_counts"] == {
        "skipped_low_risk": 1,
        "reviewed_clean": 1,
        "review_failed": 1,
        "reviewed_with_open_findings": 1,
        "stale_with_unresolved_findings": 1,
        "stale_needs_rereview": 0,
        "missing_review": 1,
        "source_review_required": 1,
    }
    assert _delivery_state.task_status_label(state) == "待审校"

    # Unsuperseded stale finding stays active in segment_risk; superseded one does not.
    assert _risk._is_active(state["findings"][1]) is True
    assert _risk._is_active(state["findings"][2]) is False
    risk_report = _risk.assess_segments(state["pairs"], findings=state["findings"])
    flagged_indexes = {item.index for item in risk_report.flagged}
    assert 4 in flagged_indexes
    assert 1 not in flagged_indexes


def test_stale_unresolved_finding_blocks_ready_label_and_pair_failed_fallback():
    state_stale = {
        "p2_done": True,
        "report_enabled": False,
        "translation_core_review_required": True,
        "pairs": [{"source": "S0.", "target": "译0。", "review_status": "reviewed_with_findings"}],
        "review_evidence": [{
            "phase": "formal_review",
            "review_scope": "current_translation",
            "review_event_id": "ev-0",
            "segment_ids": [0],
            "freshness_status": "current",
            "stale_segment_ids": [],
            "decision": "findings",
            "completion_receipt": {"status": "completed", "reviewed_segment_ids": [0]},
        }],
        "findings": [{
            "finding_id": "f-stale-orphan", "segment_id": 0, "segment_index": 0,
            "type": "review", "severity": "actionable", "status": "stale",
            "review_event_id": "ev-old", "reason": "persisted truth drifted",
        }],
    }
    assert _delivery_state.task_status_label(state_stale) == "待审校"

    state_failed_pair = {
        "p2_done": True,
        "report_enabled": False,
        "translation_core_review_required": True,
        "pairs": [{"source": "S0.", "target": "译0。", "review_status": "review_failed"}],
        "review_evidence": [],
        "findings": [],
    }
    readiness = _evidence.translation_review_readiness(state_failed_pair)
    assert readiness["failed_segment_ids"] == [0]
    assert readiness["status"] == "failed"
    assert readiness["ready"] is False
    assert _delivery_state.task_status_label(state_failed_pair) == "待审校"
