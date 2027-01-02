"""One delivery pre-check projection for GUI, CLI and future MCP consumers.

The projection is pure: callers decide whether to persist a reconciliation and
which locale renders the returned issue specs.  Both ``adapter.delivery_preview``
and ``cli_review.validate_view`` consume this module so their blocker lists and
``can_deliver`` verdict cannot drift apart.
"""
from __future__ import annotations

from typing import Any, Callable, List, Mapping


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _default_tr(template: str, **values: Any) -> str:
    return template.format(**values)


def _default_tr_n(template: str, _count: int, **values: Any) -> str:
    return template.format(**values)


def delivery_precheck(job_id: str, state: Mapping[str, Any], *,
                      validation: Mapping[str, Any] | None = None,
                      project_gate: bool = False) -> dict[str, Any]:
    """Validate ``state`` and project every delivery-pre-check fact once."""
    from folith import delivery as _delivery
    from folith import translation_evidence
    from folith import workbench_view
    from folith.engine import delivery_state
    from folith.page_scope import page_scope_for_state

    state_dict = dict(state) if isinstance(state, Mapping) else {}
    if validation is None:
        validation = delivery_state.validate_delivery_translation_state(state_dict)
    if project_gate:
        state_dict = delivery_state.project_gate_reconciliation(
            state_dict, validation)
    try:
        import core

        snapshot = core.delivery_snapshot_status(job_id, state_dict)
    except Exception:  # noqa: BLE001 - a broken snapshot is reported as not current
        snapshot = {"latest": None, "current": False, "diverged": False,
                    "integrity": False}
    review = translation_evidence.translation_review_readiness(state_dict)
    legacy_blocking = list(_delivery.unresolved_blocking(state_dict))
    review_needed = _delivery.delivery_review_required(state_dict, validation)
    blocking_count = max(len(review.get("blocking_finding_ids") or []),
                         len(legacy_blocking))
    review_ok = (not review.get("required") or bool(review.get("ready"))
                 or bool(workbench_view._risk_acceptance(state_dict, review).get(
                     "available")))
    can_accept_risk = (
        bool(state_dict.get("p2_done"))
        and not validation.get("blocking")
        and not snapshot.get("current")
        and blocking_count > 0
        and review_ok
        and not review_needed["required"]
    )
    can_deliver = (
        bool(state_dict.get("p2_done"))
        and not validation.get("blocking")
        and not snapshot.get("current")
        and not legacy_blocking
        and not review_needed["required"]
        and (not review.get("required") or bool(review.get("ready")))
    )
    try:
        import core

        status_label = core.task_status_label(state_dict, job_id)
    except Exception:  # noqa: BLE001 - labels are presentation, never gate truth
        status_label = ""
    if can_deliver:
        if status_label in {"待审校", "暂不满足交付条件"}:
            status_label = "可以冻结交付"
    elif status_label == "可以冻结交付":
        if validation.get("blocking"):
            status_label = "暂不满足交付条件"
        elif review_needed.get("required") or (
                review.get("required") and not review.get("ready")):
            status_label = "待审校"
        else:
            status_label = "暂不满足交付条件"
    reason_codes: List[str] = []

    def add_reason(value: Any) -> None:
        code = str(value or "").strip()
        if code and code not in reason_codes:
            reason_codes.append(code)

    if not can_deliver:
        if not state_dict.get("p2_done"):
            add_reason("translation_incomplete")
        for item in validation.get("issues") or []:
            if isinstance(item, Mapping):
                add_reason(item.get("code") or item.get("invariant_code"))
        for finding in validation.get("blocking_findings") or []:
            if isinstance(finding, Mapping):
                add_reason(finding.get("invariant_code") or finding.get("code"))
        if validation.get("blocking"):
            add_reason("validation_blocked")
        if str(validation.get("status") or "") == "review_required":
            add_reason("validation_review_required")
        if legacy_blocking:
            add_reason("unresolved_blocking_findings")
        if review_needed.get("required"):
            for code in review_needed.get("reasons") or []:
                add_reason(code)
            add_reason("review_required")
        if review.get("required") and not review.get("ready"):
            status = str(review.get("status") or "")
            add_reason({"missing": "review_gate_missing",
                        "stale": "review_gate_stale",
                        "failed": "review_gate_failed"}.get(
                            status, "review_gate_not_ready"))
            add_reason("review_required")
        if snapshot.get("current"):
            add_reason("snapshot_current")
        if not reason_codes:
            add_reason("delivery_not_ready")
    issue_specs: List[dict[str, Any]] = []
    for item in validation.get("issues") or []:
        message = (str(item.get("message") or item)
                   if isinstance(item, Mapping) else str(item))
        if message:
            issue_specs.append({"kind": "raw", "text": message})
    try:
        for message in _delivery.blocking_finding_messages(validation):
            issue_specs.append({"kind": "raw", "text": str(message)})
    except Exception:  # noqa: BLE001
        pass
    if review.get("required") and not review.get("ready"):
        detail = []
        for key, label in (("missing_segment_ids", "未审校"),
                           ("stale_segment_ids", "需重新审校"),
                           ("failed_segment_ids", "审校失败")):
            count = len(review.get(key) or [])
            if count:
                detail.append(f"{label} {count} 段")
        if review.get("blocking_finding_ids"):
            detail.append(f"阻断项 {len(review['blocking_finding_ids'])} 个")
        issue_specs.append({"kind": "review_incomplete",
                            "detail": "、".join(detail)})
    if legacy_blocking:
        issue_specs.append({"kind": "legacy", "count": len(legacy_blocking)})
    if review_needed["required"]:
        conflicts = int(review_needed.get("entity_conflict_count") or 0)
        issue_specs.append({"kind": "entity_conflict", "count": conflicts})
    blockers: List[dict[str, Any]] = []
    for index, finding in enumerate(legacy_blocking):
        if not isinstance(finding, Mapping):
            continue
        try:
            identifier = str(finding.get("finding_id") or finding.get("id")
                             or _delivery.finding_id(dict(finding), index))
        except Exception:  # noqa: BLE001
            identifier = str(finding.get("finding_id") or finding.get("id")
                             or index)
        segment_index = finding.get("segment_index")
        if isinstance(segment_index, bool) or not isinstance(segment_index, int):
            segment_index = None
        blockers.append({
            "id": identifier,
            "type": str(finding.get("type") or ""),
            "severity": str(finding.get("severity") or "blocking"),
            "segment_index": segment_index,
            "message": str(finding.get("summary") or finding.get("reason")
                           or finding.get("message") or ""),
            "source": "finding",
        })
    latest = snapshot.get("latest") if isinstance(snapshot, Mapping) else None
    latest = latest if isinstance(latest, Mapping) else {}
    delivery = {
        "status_label": status_label,
        "delivery_status": str(state_dict.get("delivery_status") or "draft"),
        "blocking_count": blocking_count,
        "can_deliver": bool(can_deliver),
        "validation_status": str(validation.get("status") or ""),
        "review_required": bool(review_needed.get("required")),
        "review_gate_required": bool(review.get("required")),
        "review_gate_ready": bool(review.get("ready")),
        "issues": [],
        "reason_codes": reason_codes,
        "snapshot": {
            "latest_version": latest.get("snapshot_version"),
            "current": bool(snapshot.get("current")),
            "diverged": bool(snapshot.get("diverged")),
            "integrity": bool(snapshot.get("integrity")),
        },
    }
    result = {
        "state": state_dict,
        "validation": validation,
        "delivery": delivery,
        "review": review,
        "review_needed": review_needed,
        "legacy_blocking": legacy_blocking,
        "blockers": blockers,
        "snapshot": snapshot,
        "blocking": bool(validation.get("blocking")),
        "blocking_count": blocking_count,
        "can_deliver": bool(can_deliver),
        "can_accept_risk": can_accept_risk,
        "status_label": status_label,
        "delivery_status": delivery["delivery_status"],
        "review_gate": {
            "required": bool(review.get("required")),
            "ready": bool(review.get("ready")),
            "status": review.get("status"),
        },
        "pending_review_segments": len(
            set(review.get("missing_segment_ids") or ())
            | set(review.get("stale_segment_ids") or ())
            | set(review.get("failed_segment_ids") or ())
        ) if review.get("required") else 0,
        "issue_specs": issue_specs,
    }
    # ``show``/``status`` historically expose the short delivery-fact issue
    # list (no legacy summary); keep that shape while the full
    # ``issue_messages`` drives the GUI preview and ``validate`` parity.
    quick: List[str] = []
    for item in validation.get("issues") or []:
        message = (str(item.get("message") or item)
                   if isinstance(item, Mapping) else str(item))
        if message:
            quick.append(message)
    try:
        for message in _delivery.blocking_finding_messages(validation):
            quick.append(str(message))
    except Exception:  # noqa: BLE001
        pass
    if review_needed.get("required"):
        conflicts = int(review_needed.get("entity_conflict_count") or 0)
        if conflicts:
            quick.append(f"实体冲突 {conflicts} 组未解决，需人工确认译名")
        else:
            quick.append("交付校验要求人工复核，请先处理标记的问题")
    if review.get("required") and not review.get("ready"):
        if review.get("blocking_finding_ids"):
            quick.append(
                f"阻断项 {len(review['blocking_finding_ids'])} 个待人工决定")
        else:
            quick.append("审校尚未完成")
    delivery["issues"] = quick
    scope = page_scope_for_state(state_dict)
    if scope:
        delivery["page_range"] = scope["page_range"]
        delivery["source_total_pages"] = scope["source_total_pages"]
        delivery["omitted_page_ranges"] = list(scope["omitted_page_ranges"])
        delivery["partial_page_range"] = bool(scope.get("partial"))
        delivery["page_scope"] = scope
        if scope.get("partial"):
            delivery["warnings"] = [scope["note"]]
    return result


def issue_messages(result: Mapping[str, Any], *,
                   tr: Callable[..., str] | None = None,
                   tr_n: Callable[..., str] | None = None) -> List[str]:
    """Render the shared issue specs in the caller's locale."""
    tr = tr or _default_tr
    tr_n = tr_n or _default_tr_n
    out: List[str] = []
    for spec in result.get("issue_specs") or []:
        if not isinstance(spec, Mapping):
            continue
        kind = str(spec.get("kind") or "")
        if kind == "raw":
            out.append(str(spec.get("text") or ""))
        elif kind == "review_incomplete":
            detail = str(spec.get("detail") or "")
            out.append("审校未完成" + (f"（{detail}）" if detail else ""))
        elif kind == "legacy":
            count = int(spec.get("count") or 0)
            out.append(tr_n("必须处理的问题 {v0} 个", count, v0=count))
        elif kind == "entity_conflict":
            count = int(spec.get("count") or 0)
            if count:
                out.append(tr_n(
                    "实体冲突 {v0} 组未解决，需人工确认译名", count, v0=count))
            else:
                out.append(tr("交付校验要求人工复核，请先处理标记的问题"))
    return out
