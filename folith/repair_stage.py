"""Deterministic repair pass with graceful usage-cap stop (#468)."""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from . import critical_path as _critical_path
from . import line_break_review as _line_break
from . import privacy_mode as _privacy_mode
from . import project_style as _project_style
from . import repair as _repair
from . import segmentation as _segmentation
from . import translation_evidence as _translation_evidence
from . import usage_caps


def run_deterministic_repair(
    *,
    bi: int,
    offset: int,
    batch_pairs: List[Dict[str, Any]],
    batch_sources: Sequence[str],
    batch_targets: Sequence[str],
    findings: List[Dict[str, Any]],
    blocked_local_indexes: set,
    empty_target_local_indexes: set,
    reviewable_local_indexes: Sequence[int],
    reviewable_segment_ids: Sequence[int],
    glossary: Sequence[Dict[str, Any]],
    glossary_text: str,
    style_rules: str,
    target_lang: str,
    translator_config: Mapping[str, Any],
    translator_call: Callable,
    context_packet: Any,
    ctx_prev: Sequence[str],
    ctx_next: Sequence[str],
    legacy_policy: bool,
    preserve_lines: bool,
    is_incomplete_translation: Callable,
    state: Dict[str, Any],
    committed_pairs: Any,
    paras: Sequence[str],
    document_profile: Any,
    document_synopsis: Any,
    section_digests: Any,
    findings_all: List[Dict[str, Any]],
    enable_review: bool,
    reviewer_config: Mapping[str, Any],
    reviewer_call: Callable,
    review_context: Any,
    section_profile: Any,
    source_links: Any,
    blocked_source_indexes: Any,
    evidence_findings_index: Any,
    on_caption: Optional[Callable],
) -> Dict[str, Any]:
    """Run one deterministic repair round; cap exhaustion keeps the batch."""
    import core

    repair_overlays_to_record: List[Dict[str, Any]] = []
    review_evidence_to_record: List[Dict[str, Any]] = []
    fixable = [
        f for f in findings
        if f["severity"] in ("blocking", "actionable")
        and f.get("segment_index") not in blocked_local_indexes
        and f.get("segment_index") not in empty_target_local_indexes
    ]
    outcome = {
        "findings": findings,
        "fixable": fixable,
        "batch_targets": list(batch_targets),
        "repair_overlays": repair_overlays_to_record,
        "review_evidence": review_evidence_to_record,
        "cap_stop": None,
    }
    if not fixable or len(fixable) > 8:
        return outcome
    try:
        if on_caption:
            on_caption(f"批次 {bi + 1} 发现 {len(fixable)} 个确定性问题，正在自动修复...")
        repair_local_indexes = [
            index for index in range(len(batch_pairs))
            if index not in blocked_local_indexes
        ]
        repair_local_position = {
            local_index: position
            for position, local_index in enumerate(repair_local_indexes)
        }
        repair_findings = [
            {**finding,
             "segment_index": repair_local_position[finding["segment_index"]]}
            for finding in fixable
        ]
        repaired = core.repair_batch(
            [batch_sources[index] for index in repair_local_indexes],
            [batch_targets[index] for index in repair_local_indexes],
            repair_findings, glossary_text,
            style_rules, target_lang,
            translator_config["provider"],
            translator_config["api_key"],
            translator_config["model"],
            call_llm_fn=translator_call,
            context_packet=context_packet,
            ctx_prev=ctx_prev, ctx_next=ctx_next,
            legacy_policy=legacy_policy)
        if repaired and len(repaired) == len(repair_local_indexes):
            formal_targets = list(batch_targets)
            shadow_targets, repair_decisions = _repair.apply_repair_candidates(
                formal_targets, repaired, repair_local_indexes,
                batch_pairs, findings=fixable, sources=batch_sources,
                is_incomplete=is_incomplete_translation,
                target_lang=target_lang, glossary_entries=glossary,
                normalise=lambda value, source: _segmentation.target_line_text(
                    source, core.clean_xml_chars(value), preserve_lines=preserve_lines))
            overlay = _repair.create_overlay(
                formal_targets, shadow_targets, fixable, "deterministic",
                sources=batch_sources,
                finding_segment_ids=[offset + f["segment_index"] for f in fixable],
                repair_decisions=repair_decisions)
            shadow_findings = core.check_translation_batch(
                batch_sources, shadow_targets, glossary, target_lang,
                section_profile=section_profile,
                document_profile=document_profile,
                source_links=source_links, concept_decisions=state.get("concept_decisions"))
            shadow_findings.extend(_project_style.check_state_batch(
                batch_sources, shadow_targets, state))
            shadow_findings = core._globalize_batch_findings(shadow_findings, offset)
            shadow_findings = [
                finding for finding in shadow_findings
                if (isinstance(finding.get("segment_index"), int)
                    and finding["segment_index"] - offset
                    not in blocked_local_indexes)
            ]
            blind_findings, blind_failed, blind_trace = [], False, None
            if enable_review and not any(
                    f["severity"] in ("blocking", "actionable")
                    for f in shadow_findings):
                with _critical_path.phase("repair_shadow_state_copy") as _copy_sink:
                    # #656: bind the live lists; the evidence index views them
                    # read-only and freezes its own length, so no copy (and no
                    # lock) is needed.
                    current_pairs = committed_pairs
                    current_findings_all = findings_all
                    _copy_sink.traversed(2)
                shadow_index = core._translation_evidence_index(
                    paras, current_pairs, batch_pairs, glossary, document_profile,
                    document_synopsis, section_digests, current_findings_all,
                    blind=True,
                    candidate_targets={offset + j: shadow_targets[j]
                                       for j in reviewable_local_indexes},
                    blocked_source_indexes=blocked_source_indexes,
                    findings_index=evidence_findings_index)
                reviewable_pairs = [batch_pairs[j]
                                    for j in reviewable_local_indexes]
                reviewable_targets = [shadow_targets[j]
                                      for j in reviewable_local_indexes]
                shadow_packet = _translation_evidence.build_runtime_review_packet(
                    state, reviewable_pairs, reviewable_segment_ids, glossary,
                    deterministic_checks=shadow_findings,
                    review_context=review_context,
                    candidate_targets={offset + j: shadow_targets[j]
                                       for j in reviewable_local_indexes},
                    blind=True,
                )
                blind_findings, blind_failed, blind_trace = \
                    _translation_evidence.review_translation_batch_with_evidence(
                        [batch_sources[j] for j in reviewable_local_indexes],
                        reviewable_targets, glossary_text, style_rules,
                        target_lang, reviewer_config["provider"],
                        reviewer_config["api_key"], reviewer_config["model"],
                        shadow_index, call_llm=reviewer_call, blind=True,
                        segment_ids=reviewable_segment_ids,
                        review_identity={
                            "input_hash": overlay["input_hash"],
                            "candidate_hash": overlay["candidate_hash"],
                        }, translation_core_packet=shadow_packet)
                if blind_trace:
                    review_evidence_to_record.append({
                        "batch": bi, "phase": "shadow_repair", **blind_trace})
            overlay = _repair.evaluate_overlay(
                overlay, shadow_findings, blind_findings, blind_failed,
                review_identity=(blind_trace or {}).get("review_identity"))
            repair_overlays_to_record.append({
                "batch": bi, "offset": offset, **overlay,
                "blind_trace": blind_trace,
            })
            promoted = _repair.promoted_targets(overlay)
            from . import epub_emphasis_keep as _emp_keep
            for j, pair in enumerate(batch_pairs):
                if not pair["from_tm"]:
                    _emp_keep.apply_target_update_preserving_emphasis(pair, promoted[j])
                    _line_break.mark_if_mismatch(
                        pair, batch_sources[j], pair["target"])
        batch_targets = [p["target"] for p in batch_pairs]
        findings = [
            finding for finding in core.check_translation_batch(
                batch_sources, batch_targets, glossary, target_lang,
                section_profile=section_profile,
                document_profile=document_profile,
                source_links=source_links, concept_decisions=state.get("concept_decisions"))
            if finding.get("segment_index") not in blocked_local_indexes
        ]
        findings.extend(_project_style.check_state_batch(
            batch_sources, batch_targets, state))
    except Exception as exc:
        if _privacy_mode.is_privacy_blocked_error(exc):
            raise
        if usage_caps.is_cap_stop(exc):
            repair_overlays_to_record.append({
                "batch": bi, "offset": offset, "source": "deterministic",
                "status": "rejected", "rejection": "usage_cap_reached",
                "error": str(exc)[:240],
            })
            outcome["cap_stop"] = exc
            outcome["repair_overlays"] = repair_overlays_to_record
            outcome["review_evidence"] = review_evidence_to_record
            return outcome
        repair_overlays_to_record.append({
            "batch": bi, "offset": offset, "source": "deterministic",
            "status": "rejected", "rejection": "repair_error",
            "error": str(exc)[:240],
        })
    outcome["findings"] = findings
    outcome["fixable"] = fixable
    outcome["batch_targets"] = list(batch_targets)
    outcome["repair_overlays"] = repair_overlays_to_record
    outcome["review_evidence"] = review_evidence_to_record
    return outcome
