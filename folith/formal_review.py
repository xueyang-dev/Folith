"""Independent formal review of one translated batch, plus suggestion checks."""
from __future__ import annotations

import json
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import line_break_review as _line_break
from .engine import link_integrity as _link_integrity
from . import privacy_mode as _privacy_mode
from . import repair as _repair
from . import review_gate as _review_gate
from . import review_scheduler as _review_scheduler
from . import segmentation as _segmentation
from . import translation_evidence as _translation_evidence
from . import workflow_errors as _workflow_errors


_ISOLATABLE_REVIEW_FAILURE_KINDS = frozenset({
    "non_json_response",
    "invalid_findings_schema",
    "invalid_segment_id",
    "invalid_evidence_refs",
    "invalid_diagnostics",
    "invalid_evidence_requests",
    "evidence_round_exhausted",
})


def _complete_semantic_repairs(findings, pairs, offset, target_lang, config, call):
    """Send unresolved meaning changes through the normal QA + blind review path."""
    pending = {}
    semantic = {"semantic_accuracy", "translation_completion", "source_language_residue"}
    for item in findings:
        sid = item.get("segment_id")
        if (item.get("severity") == "blocking" or not isinstance(sid, int)
                or not 0 <= sid - offset < len(pairs)):
            continue
        pair = pairs[sid - offset]
        if pair.get("from_tm") or (item.get("category") not in semantic
                                   and item.get("severity") != "actionable"):
            continue
        pending.setdefault(sid, []).append(item)
    # A single already-complete proposal can go straight to the blind check.
    # Two independent proposals often each leave the other error in place.
    pending = {sid: items for sid, items in pending.items()
               if len(items) > 1 or (items[0].get("category") in semantic and
                  (items[0].get("severity") != "actionable" or not items[0].get("suggested_target")))}
    if not pending:
        return
    payload = [{"id": sid, "source": pairs[sid-offset]["source"],
                "target": pairs[sid-offset]["target"],
                "issues": [{"problem": item.get("explanation") or item.get("reason"),
                            "suggestion": item.get("suggested_target")} for item in items]}
               for sid, items in pending.items()]
    # Never send competing partial drafts to independent adoption, even
    # if the joint proposal is absent. Keep the individual findings open.
    for items in pending.values():
        if len(items) > 1:
            for item in items:
                item.pop("suggested_target", None)
    try:
        raw = _translation_evidence._call(
            call, config["provider"], config["api_key"], config["model"],
            "只复核真实语义错误和整条漏译。核对原文后仅对确有问题的条目给出完整修订译文，"
            "同段的建议可能各自只改一处。请逐一核实，合并所有成立的修改，每段仅返回一份完整译文。保留原文数字、注号和专名。风格偏好或不确定时省略。只返回 JSON 对象，"
            "键为给定的数字 id 字符串，值为完整译文。目标语言为" + target_lang,
            json.dumps(payload, ensure_ascii=False))
    except Exception as exc:
        if (_privacy_mode.is_privacy_blocked_error(exc)
                or getattr(exc, "reason", None) == "usage_cap_reached"):
            raise
        return
    text = raw.strip() if isinstance(raw, str) else ""
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    try:
        fixes = json.loads(text)
    except (ValueError, TypeError):
        return
    if not isinstance(fixes, dict):
        return
    for sid, items in pending.items():
        candidate = fixes.get(str(sid))
        if (isinstance(candidate, str) and candidate.strip()
                and candidate.strip() != pairs[sid-offset]["target"]):
            first = items[0]
            if len(items) > 1:
                first["component_findings"] = [dict(item) for item in items]
                details = "；".join(str(item.get("explanation") or item.get("reason")
                                       or item.get("summary") or "") for item in items)
                first.update(reason=details, explanation=details, summary=details,
                             source_span=None, target_span=None)
                others = {id(item) for item in items[1:]}
                findings[:] = [item for item in findings if id(item) not in others]
            first.update(severity="actionable", suggested_target=candidate.strip())


def review_batch_with_isolation(
    *,
    state_ref: Dict[str, Any],
    batch_pairs: Sequence[Dict[str, Any]],
    batch_sources: Sequence[str],
    batch_targets: Sequence[str],
    offset: int,
    formal_segment_ids: Sequence[int],
    deterministic_checks: Sequence[Dict[str, Any]],
    glossary: Sequence[Dict[str, Any]],
    glossary_text: str,
    style_rules: str,
    target_lang: str,
    reviewer_config: Dict[str, Any],
    reviewer_call: Callable,
    evidence_index: Any,
    review_context: Dict[str, Any],
    formal_packet: Optional[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Run formal batch review; isolate non-fatal schema failures by halving down to individual segments.

    Transport errors, packet/language mismatches, privacy blocks, usage caps and
    fatal provider failures are never split-retried.  Healthy batches make the
    exact single call they always made.
    """
    ids = list(formal_segment_ids)
    sources = [batch_sources[sid - offset] for sid in ids]
    targets = [batch_targets[sid - offset] for sid in ids]
    rfindings, failed, review_trace = (
        _translation_evidence.review_translation_batch_with_evidence(
            sources, targets, glossary_text, style_rules, target_lang,
            reviewer_config["provider"], reviewer_config["api_key"],
            reviewer_config["model"], evidence_index, call_llm=reviewer_call,
            segment_ids=ids, translation_core_packet=formal_packet,
            source_analysis=state_ref.get("review_mode") == "always",
        )
    )
    if not failed and state_ref.get("review_mode") == "always":
        _complete_semantic_repairs(rfindings, batch_pairs, offset, target_lang,
                                   reviewer_config, reviewer_call)
        receipt = review_trace.get("completion_receipt") if isinstance(review_trace, dict) else None
        if isinstance(receipt, dict):
            receipt["finding_count"] = len(rfindings)
    single_outcome = {
        "segment_ids": ids,
        "findings": rfindings,
        "failed": bool(failed),
        "trace": review_trace,
    }
    if not failed or len(ids) <= 1:
        return [single_outcome], None
    failure_kind = str((review_trace or {}).get("failure_kind") or "")
    error_text = str((review_trace or {}).get("error") or "")
    if (
        failure_kind not in _ISOLATABLE_REVIEW_FAILURE_KINDS
        or _workflow_errors.fatal_reason(RuntimeError(error_text))
    ):
        return [single_outcome], None

    mid = len(ids) // 2
    parent_id_set = set(ids)
    sub_outcomes: List[Dict[str, Any]] = []
    for part_ids in (ids[:mid], ids[mid:]):
        part_pairs = [batch_pairs[sid - offset] for sid in part_ids]
        part_id_set = set(part_ids)
        part_checks = [
            f for f in deterministic_checks
            if isinstance(f, dict)
            and (f.get("segment_id", f.get("segment_index")) in part_id_set)
        ]
        # Exclude uncommitted sibling segments from the split half's dependency
        # truth so committing the parent batch does not immediately stale both halves.
        part_context = dict(review_context or {})
        for dep_key in ("_dependency_segment_ids", "_dependency_target_segment_ids"):
            if dep_key in part_context:
                part_context[dep_key] = sorted(
                    {
                        d for d in (part_context.get(dep_key) or [])
                        if isinstance(d, int) and not isinstance(d, bool)
                        and (d not in parent_id_set or d in part_id_set)
                    } | part_id_set
                )
        part_packet = _translation_evidence.build_runtime_review_packet(
            state_ref, part_pairs, part_ids, glossary,
            deterministic_checks=part_checks,
            review_context=part_context,
        ) if formal_packet is not None else None
        children, _ = review_batch_with_isolation(
            state_ref=state_ref, batch_pairs=batch_pairs, batch_sources=batch_sources,
            batch_targets=batch_targets, offset=offset, formal_segment_ids=part_ids,
            deterministic_checks=part_checks, glossary=glossary, glossary_text=glossary_text,
            style_rules=style_rules, target_lang=target_lang, reviewer_config=reviewer_config,
            reviewer_call=reviewer_call, evidence_index=evidence_index,
            review_context=part_context, formal_packet=part_packet,
        )
        sub_outcomes.extend(children)
    return sub_outcomes, review_trace


def execute_batch_review(
    snapshot: _review_scheduler.BatchReviewSnapshot,
    reviewer_call: Callable,
    reviewer_config: Dict[str, Any],
    job_id: str,
    enable_review: bool,
) -> _review_scheduler.ReviewResult:
    """Worker task that executes semantic review & suggestion verification on an immutable snapshot.

    Operates strictly on snapshot data; performs zero shared state mutations.
    """
    import core

    preserve_lines = _line_break.preserve_lines(snapshot.state_ref)
    _llm_before = core.llm_thread_stats()
    started_at = time.perf_counter()
    if not enable_review:
        return _review_scheduler.ReviewResult(
            batch_index=snapshot.batch_index,
            offset=snapshot.offset,
            review_succeeded=False,
            review_failed=False,
            rfindings=[],
            review_trace=None,
            review_event_id=None,
            formal_records=[],
            promoted_review_events=[],
            repair_overlays=[],
            review_evidence=[],
            accepted_suggestions={},
            started_at_s=started_at,
            finished_at_s=time.perf_counter(),
            total_wall_s=0.0,
        )
    if not snapshot.formal_segment_ids:
        skipped = bool(snapshot.review_gate_skip)
        return _review_scheduler.ReviewResult(
            batch_index=snapshot.batch_index,
            offset=snapshot.offset,
            review_succeeded=not skipped,
            review_failed=False,
            rfindings=[],
            review_trace=None,
            review_event_id=None,
            formal_records=[],
            promoted_review_events=[],
            repair_overlays=[],
            review_evidence=[],
            accepted_suggestions={},
            review_skipped=skipped,
            review_skip_reason=(str(snapshot.review_gate_reason or "")
                                if skipped else ""),
            started_at_s=started_at,
            finished_at_s=time.perf_counter(),
            total_wall_s=0.0,
        )
    if snapshot.review_gate_skip:
        # Deterministic gating decided this batch does not need independent
        # review.  Report it as skipped with explicit provenance: no review
        # happened, so nothing is marked reviewed, approved or TM-eligible.
        skip_event_id = (
            f"translation-review-{job_id}-{snapshot.batch_index}-skipped-low-risk")
        skip_trace = {
            "blind": False,
            "segment_ids": list(snapshot.formal_segment_ids),
            "rounds": [],
            "requests": [],
            "evidence_ids": [],
            "decision": _review_gate.SKIPPED_LOW_RISK,
            "review_identity": {},
            "review_mode": _review_gate.REVIEW_MODE_RISK_SELECTIVE,
            "skip_reason": snapshot.review_gate_reason,
            "risk_signals": dict(snapshot.review_gate_signals or {}),
            "completion_receipt": {
                "status": _review_gate.SKIPPED_LOW_RISK,
                "reviewed_segment_ids": [],
                "reviewed_unit_count": 0,
                "finding_count": 0,
                "evidence_ids": [],
                "review_identity": {},
            },
        }
        return _review_scheduler.ReviewResult(
            batch_index=snapshot.batch_index,
            offset=snapshot.offset,
            review_succeeded=False,
            review_failed=False,
            rfindings=[],
            review_trace=skip_trace,
            review_event_id=skip_event_id,
            formal_records=[],
            promoted_review_events=[],
            repair_overlays=[],
            review_evidence=[],
            accepted_suggestions={},
            review_skipped=True,
            review_skip_reason=snapshot.review_gate_reason,
            review_skip_trace=skip_trace,
            started_at_s=started_at,
            finished_at_s=time.perf_counter(),
            total_wall_s=0.0,
        )

    rfindings = []
    review_failed = False
    review_succeeded = False
    review_trace = None
    review_event_id = None
    formal_records = []
    promoted_review_events = []
    repair_overlays = []
    review_evidence = []
    accepted_suggestions = {}

    formal_event_base = (
        f"translation-review-{job_id}-{snapshot.batch_index}-formal-"
        f"{snapshot.base_evidence_count}"
    )
    raw_outcomes, parent_failed_trace = review_batch_with_isolation(
        state_ref=snapshot.state_ref,
        batch_pairs=snapshot.batch_pairs,
        batch_sources=snapshot.source_texts,
        batch_targets=snapshot.generated_targets,
        offset=snapshot.offset,
        formal_segment_ids=snapshot.formal_segment_ids,
        deterministic_checks=core._globalize_batch_findings(
            [
                f for f in snapshot.deterministic_findings
                if f.get("segment_index") not in snapshot.blocked_local_indexes
            ],
            snapshot.offset,
        ),
        glossary=snapshot.glossary,
        glossary_text=snapshot.glossary_text,
        style_rules=snapshot.style_rules,
        target_lang=snapshot.target_lang,
        reviewer_config=reviewer_config,
        reviewer_call=reviewer_call,
        evidence_index=snapshot.evidence_index,
        review_context=snapshot.review_context,
        formal_packet=snapshot.formal_packet,
    )
    is_split = len(raw_outcomes) > 1
    if is_split and parent_failed_trace is not None:
        parent_failed_trace["review_event_id"] = f"{formal_event_base}-split-parent"
    split_outcomes: List[Dict[str, Any]] = []
    review_event_id = formal_event_base
    review_trace = raw_outcomes[0]["trace"] if not is_split else None
    rfindings = []
    global_to_local = {
        snapshot.offset + index: index for index in range(len(snapshot.batch_pairs))
    }
    for part_idx, outcome in enumerate(raw_outcomes):
        part_event_id = (
            f"{formal_event_base}-split-{part_idx}" if is_split else formal_event_base
        )
        part_trace = outcome["trace"]
        if part_trace is not None:
            part_trace["review_event_id"] = part_event_id
        part_records: List[Dict[str, Any]] = []
        if outcome["failed"]:
            review_failed = True
        else:
            review_succeeded = True
            rfindings.extend(outcome["findings"])
            for rf in outcome["findings"]:
                sev = rf.get("severity")
                if sev not in ("blocking", "actionable", "informational"):
                    continue
                segment_id = rf.get("segment_id")
                idx = global_to_local.get(segment_id)
                if idx is None:
                    continue
                record = core._review_finding_record(rf, part_event_id)
                if (
                    sev == "actionable"
                    and rf.get("suggested_target")
                    and idx not in snapshot.blocked_local_indexes
                    and not snapshot.batch_pairs[idx].get("from_tm")
                ):
                    suggested = _segmentation.target_line_text(
                        snapshot.source_texts[idx],
                        core.clean_xml_chars(rf["suggested_target"]),
                        preserve_lines=preserve_lines,
                    ).strip()
                    if suggested:
                        old_target = snapshot.generated_targets[idx]
                        overlay = _repair.create_overlay(
                            [old_target],
                            [suggested],
                            [rf],
                            "review_suggested",
                            sources=[snapshot.source_texts[idx]],
                            finding_segment_ids=[segment_id],
                        )
                        recheck = core._globalize_batch_findings(
                            core.check_translation_batch(
                                [snapshot.source_texts[idx]],
                                [suggested],
                                snapshot.glossary,
                                snapshot.target_lang,
                                section_profile=snapshot.section_profile,
                                document_profile=snapshot.document_profile,
                                source_links=_link_integrity.source_links_from_state(snapshot.state_ref) or None,
                                concept_decisions=snapshot.state_ref.get("concept_decisions"),
                            ),
                            segment_id,
                        )
                        blind_trace = None
                        blind_findings = []
                        blind_failed = False
                        if not any(f["severity"] in ("blocking", "actionable") for f in recheck):
                            blind_index = core._translation_evidence_index(
                                snapshot.paras,
                                snapshot.committed_pairs,
                                snapshot.batch_pairs,
                                snapshot.glossary,
                                snapshot.document_profile,
                                snapshot.document_synopsis,
                                snapshot.section_digests,
                                snapshot.findings_all,
                                blind=True,
                                candidate_targets={segment_id: suggested},
                            )
                            suggested_packet = _translation_evidence.build_runtime_review_packet(
                                snapshot.state_ref,
                                [snapshot.batch_pairs[idx]],
                                [segment_id],
                                snapshot.glossary,
                                deterministic_checks=recheck,
                                review_context=snapshot.review_context,
                                candidate_targets={segment_id: suggested},
                                blind=True,
                            )
                            blind_findings, blind_failed, blind_trace = (
                                _translation_evidence.review_translation_batch_with_evidence(
                                    [snapshot.source_texts[idx]],
                                    [suggested],
                                    snapshot.glossary_text,
                                    snapshot.style_rules,
                                    snapshot.target_lang,
                                    reviewer_config["provider"],
                                    reviewer_config["api_key"],
                                    reviewer_config["model"],
                                    blind_index,
                                    call_llm=reviewer_call,
                                    blind=True,
                                    segment_ids=[segment_id],
                                    review_identity={
                                        "input_hash": overlay["input_hash"],
                                        "candidate_hash": overlay["candidate_hash"],
                                    },
                                    translation_core_packet=suggested_packet,
                                )
                            )
                        overlay = _repair.evaluate_overlay(
                            overlay,
                            recheck,
                            blind_findings,
                            blind_failed,
                            review_identity=(blind_trace or {}).get("review_identity"),
                        )
                        repair_overlays.append({
                            "batch": snapshot.batch_index,
                            "offset": snapshot.offset,
                            "batch_local_ordinal": idx,
                            "segment_id": segment_id,
                            **overlay,
                            "blind_trace": blind_trace,
                        })
                        if overlay["status"] == "accepted":
                            accepted_suggestions[idx] = suggested
                            if not _line_break.is_mismatch(
                                    snapshot.source_texts[idx], suggested) and blind_trace:
                                promoted_review_events.append((
                                    blind_trace,
                                    f"translation-review-{job_id}-{snapshot.batch_index}-suggested-"
                                    f"{segment_id}-{len(promoted_review_events)}",
                                    segment_id,
                                ))
                        else:
                            record["suggested_target"] = suggested
                            part_records.append(record)
                            if blind_trace:
                                review_evidence.append({
                                    "batch": snapshot.batch_index,
                                    "phase": "suggested_shadow_review",
                                    **blind_trace,
                                })
                        continue
                part_records.append(record)
        formal_records.extend(part_records)
        if is_split:
            split_outcomes.append({
                "segment_ids": list(outcome["segment_ids"]),
                "failed": bool(outcome["failed"]),
                "trace": part_trace,
                "event_id": part_event_id,
                "records": part_records,
            })

    finished_at = time.perf_counter()
    _llm_delta = core.llm_thread_stats_delta(_llm_before)
    return _review_scheduler.ReviewResult(
        batch_index=snapshot.batch_index,
        offset=snapshot.offset,
        review_succeeded=review_succeeded,
        review_failed=review_failed,
        rfindings=rfindings,
        review_trace=review_trace,
        review_event_id=review_event_id,
        formal_records=formal_records,
        promoted_review_events=promoted_review_events,
        repair_overlays=repair_overlays,
        review_evidence=review_evidence,
        accepted_suggestions=accepted_suggestions,
        split_outcomes=split_outcomes,
        parent_failed_trace=parent_failed_trace,
        api_latency_s=float(_llm_delta.get("api_latency_s", 0.0) or 0.0),
        llm_requests=int(_llm_delta.get("requests", 0) or 0),
        llm_failures=int(_llm_delta.get("failures", 0) or 0),
        started_at_s=started_at,
        finished_at_s=finished_at,
        total_wall_s=finished_at - started_at,
    )
