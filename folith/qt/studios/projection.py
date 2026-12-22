"""Pure, read-only projection of engine state into a StudioSnapshot (#945).

This module is intentionally Qt-free: it imports no PySide6, paints nothing
and creates no widgets.  It folds the real concurrency/runtime/review/delivery
facts that the engine already records into immutable seats and zones:

* planning & terminology: fixed 2 seats (archivist + terminologist);
* translators: 1–6 visible seats mapped 1:1 to ``effective_concurrency``,
  with a ``+N 席`` overflow badge above 6;
* reviewers: 0–4 seats mapped 1:1 to independent review being enabled and
  ``review_overlap_max_in_flight``; 0 seats and the
  ``本任务未启用审校`` marker when independent review is disabled;
* delivery: 1 seat; chief editor: 1 desk.

Every seat is in exactly one of ``working`` / ``idle`` / ``needs_chief``.
``needs_chief`` always wins over ``working``.  Missing engine facts stay
``None``; the caller can inspect :attr:`StudioSnapshot.missing_fields`.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from folith import delivery as _delivery
from folith import role_events as _role_events
from folith import translation_evidence as _translation_evidence

__all__ = [
    "CHIEF_SEATS",
    "DELIVERY_SEATS",
    "HINT_BLOCKING",
    "HINT_DELIVERY_BLOCKED",
    "HINT_DELIVERY_READY",
    "HINT_FAILED",
    "HINT_NONE",
    "HINT_PENDING_APPROVAL",
    "HINT_REVIEW_NEEDED",
    "HINT_TERMS_CONFLICT",
    "HINT_TERMS_LOCKED",
    "HINT_TERMS_PENDING",
    "PLANNING_SEATS",
    "REVIEWER_MAX_SEATS",
    "REVIEW_DISABLED_NOTICE",
    "ROLE_ARCHIVIST",
    "ROLE_CHIEF",
    "ROLE_DELIVERER",
    "ROLE_LABELS",
    "ROLE_REVIEWER",
    "ROLE_TERMINOLOGIST",
    "ROLE_TRANSLATOR",
    "STATE_IDLE",
    "STATE_NEEDS_CHIEF",
    "STATE_WORKING",
    "StudioRoleEvent",
    "StudioSeat",
    "StudioSnapshot",
    "StudioZone",
    "TRANSLATOR_MAX_SEATS",
    "ZONE_CHIEF",
    "ZONE_DELIVERY",
    "ZONE_ORDER",
    "ZONE_PLANNING",
    "ZONE_REVIEWERS",
    "ZONE_TRANSLATORS",
    "ZONE_TITLES",
    "build_snapshot",
    "build_studio_snapshot",
    "project",
    "project_studio",
    "project_studio_snapshot",
    "studio_snapshot",
]

ZONE_PLANNING = "planning"
ZONE_TRANSLATORS = "translators"
ZONE_REVIEWERS = "reviewers"
ZONE_DELIVERY = "delivery"
ZONE_CHIEF = "chief"
ZONE_ORDER = (ZONE_PLANNING, ZONE_TRANSLATORS, ZONE_REVIEWERS,
              ZONE_DELIVERY, ZONE_CHIEF)
ZONE_TITLES = {
    ZONE_PLANNING: "策划与术语",
    ZONE_TRANSLATORS: "译员",
    ZONE_REVIEWERS: "审校",
    ZONE_DELIVERY: "交付",
    ZONE_CHIEF: "总编席",
}

ROLE_ARCHIVIST = "archivist"
ROLE_TERMINOLOGIST = "terminologist"
ROLE_TRANSLATOR = "translator"
ROLE_REVIEWER = "reviewer"
ROLE_DELIVERER = "deliverer"
ROLE_CHIEF = "chief_editor"
ROLE_LABELS = {
    ROLE_ARCHIVIST: "建档助理",
    ROLE_TERMINOLOGIST: "术语专员",
    ROLE_TRANSLATOR: "译员",
    ROLE_REVIEWER: "审校",
    ROLE_DELIVERER: "交付专员",
    ROLE_CHIEF: "总编",
}

STATE_WORKING = "working"
STATE_IDLE = "idle"
STATE_NEEDS_CHIEF = "needs_chief"

HINT_NONE = "none"
HINT_PENDING_APPROVAL = "pending_approval"
HINT_TERMS_PENDING = "terms_pending"
HINT_TERMS_LOCKED = "terms_locked"
HINT_TERMS_CONFLICT = "terms_conflict"
HINT_REVIEW_NEEDED = "review_needed"
HINT_BLOCKING = "blocking"
HINT_FAILED = "failed"
HINT_DELIVERY_BLOCKED = "delivery_blocked"
HINT_DELIVERY_READY = "delivery_ready"

PLANNING_SEATS = 2
TRANSLATOR_MAX_SEATS = 6
REVIEWER_MAX_SEATS = 4
DELIVERY_SEATS = 1
CHIEF_SEATS = 1
REVIEW_DISABLED_NOTICE = "本任务未启用审校"
_DEFAULT_REVIEW_IN_FLIGHT = 2

_ACTIVE_RUNTIME_STATUSES = frozenset({
    "running", "waiting_external", "pausing", "cancelling",
    "starting", "queued", "resume_requested", "retrying",
})
_FAILED_RUNTIME_STATUSES = frozenset({"failed", "stalled", "interrupted"})
_PENDING_APPROVAL_STATUSES = frozenset({
    "pending", "pending_approval", "awaiting_approval", "awaiting_chief",
    "needs_approval", "needs_chief", "waiting_approval", "waiting_manual",
    "待审批", "待总编审批", "待术语确认",
})
_APPROVED_APPROVAL_STATUSES = frozenset({
    "approved", "accepted", "confirmed", "completed", "done", "rejected",
    "cancelled", "canceled", "dismissed", "已批准", "已确认", "已拒绝",
})


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off", ""}:
            return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    return None


def _sequence(value: Any) -> Tuple[Any, ...]:
    if isinstance(value, (list, tuple)):
        return tuple(value)
    if isinstance(value, (set, frozenset)):
        return tuple(sorted(value, key=str))
    return ()


def _batch_values(value: Any) -> Tuple[int, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple, set, frozenset)):
        raw: Iterable[Any] = value
    else:
        raw = (value,)
    numbers = set()
    for item in raw:
        number = _int(item)
        if number is not None:
            numbers.add(number)
    return tuple(sorted(numbers))


def _normalize_runtime(runtime: Any) -> Mapping[str, Any]:
    if not isinstance(runtime, Mapping):
        return {}
    nested = runtime.get("runtime")
    if isinstance(nested, Mapping):
        merged = dict(nested)
        for key, value in runtime.items():
            if key == "runtime":
                continue
            if value not in (None, "", {}, []):
                merged[key] = value
        return merged
    return dict(runtime)


def _pipeline_config(state: Mapping[str, Any],
                     runtime: Mapping[str, Any]) -> Mapping[str, Any]:
    config = _mapping(state.get("pipeline_config"))
    if not config:
        config = _mapping(runtime.get("pipeline_config"))
    return config


def _first_int(*values: Any) -> Optional[int]:
    for value in values:
        number = _int(value)
        if number is not None:
            return number
    return None


def _first_bool(*values: Any) -> Optional[bool]:
    for value in values:
        flag = _bool(value)
        if flag is not None:
            return flag
    return None


def _first_nonempty_sequence(*values: Any) -> Tuple[int, ...]:
    for value in values:
        if value is None:
            continue
        batches = _batch_values(value)
        if batches:
            return batches
    return ()


def _has_any_sequence(*values: Any) -> bool:
    return any(value is not None for value in values)


def _state_pairs(state: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    pairs = state.get("pairs")
    if isinstance(pairs, list):
        return pairs
    return []


def _state_paras(state: Mapping[str, Any]) -> List[Any]:
    paras = state.get("paras")
    return list(paras) if isinstance(paras, list) else []


def _sections(state: Mapping[str, Any]) -> Tuple[dict, ...]:
    profile = _mapping(state.get("document_profile"))
    raw = profile.get("sections")
    if not isinstance(raw, list):
        raw = state.get("sections") if isinstance(state.get("sections"), list) else []
    sections = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        start = _int(item.get("start_segment"))
        end = _int(item.get("end_segment"))
        if start is None or end is None or start < 0 or end < start:
            continue
        section_id = _text(item.get("section_id") or item.get("id")) or ""
        topic = _text(item.get("topic") or item.get("label")) or ""
        sections.append({
            "section_id": section_id,
            "topic": topic,
            "start_segment": start,
            "end_segment": end,
        })
    sections.sort(key=lambda row: (
        row["start_segment"], row["end_segment"], row["section_id"]))
    return tuple(sections)


def _batch_ranges_from_value(value: Any) -> Dict[int, Tuple[int, int]]:
    ranges: Dict[int, Tuple[int, int]] = {}
    if isinstance(value, Mapping):
        for raw_key, raw_range in value.items():
            batch = _int(raw_key)
            if batch is None:
                continue
            if isinstance(raw_range, Mapping):
                start = _first_int(raw_range.get("start_segment"),
                                   raw_range.get("start"))
                end = _first_int(raw_range.get("end_segment"),
                                 raw_range.get("end"))
            elif isinstance(raw_range, (list, tuple)) and len(raw_range) >= 2:
                start, end = _int(raw_range[0]), _int(raw_range[1])
            else:
                start = end = None
            if start is not None and end is not None and 0 <= start <= end:
                ranges[batch] = (start, end)
    elif isinstance(value, (list, tuple)):
        for position, raw_range in enumerate(value):
            batch = position
            if isinstance(raw_range, Mapping):
                batch = _first_int(raw_range.get("batch"),
                                   raw_range.get("batch_index"),
                                   raw_range.get("index"), position)
                start = _first_int(raw_range.get("start_segment"),
                                   raw_range.get("start"))
                end = _first_int(raw_range.get("end_segment"),
                                 raw_range.get("end"))
            elif isinstance(raw_range, (list, tuple)) and len(raw_range) >= 2:
                start, end = _int(raw_range[0]), _int(raw_range[1])
            else:
                start = end = None
            if batch is not None and start is not None and end is not None \
                    and 0 <= start <= end:
                ranges[batch] = (start, end)
    return ranges


def _batch_segment_range(
    batch_value: int,
    *,
    explicit_ranges: Mapping[int, Tuple[int, int]],
    batch_size: Optional[int],
    total_segments: int,
    zero_based: bool,
) -> Optional[Tuple[int, int]]:
    if batch_value in explicit_ranges:
        return explicit_ranges[batch_value]
    if zero_based and (batch_value + 1) in explicit_ranges:
        return explicit_ranges[batch_value + 1]
    if not zero_based and (batch_value - 1) in explicit_ranges:
        return explicit_ranges[batch_value - 1]
    if not batch_size or batch_size <= 0 or total_segments <= 0:
        return None
    index = batch_value if zero_based else batch_value - 1
    if index < 0:
        index = 0
    start = index * batch_size
    if start >= total_segments:
        return None
    end = min(total_segments - 1, start + batch_size - 1)
    return (start, end)


def _section_info_for_ranges(
    sections: Sequence[Mapping[str, Any]],
    segment_range: Optional[Tuple[int, int]],
) -> Tuple[Tuple[str, ...], Optional[str]]:
    if not sections or segment_range is None:
        return (), None
    start, end = segment_range
    matched = [section for section in sections
               if section["start_segment"] <= end
               and section["end_segment"] >= start]
    if not matched:
        return (), None
    ids = tuple(
        str(section.get("section_id") or section.get("topic") or "")
        for section in matched
        if section.get("section_id") or section.get("topic"))
    labels = [str(section.get("topic") or section.get("section_id") or "")
              for section in matched if section.get("topic") or section.get("section_id")]
    if not labels:
        return ids, None
    chapter_range = labels[0] if len(labels) == 1 else f"{labels[0]}–{labels[-1]}"
    return ids, chapter_range


def _progress_for_ranges(
    pairs: Sequence[Mapping[str, Any]],
    segment_range: Optional[Tuple[int, int]],
) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    if not pairs or segment_range is None:
        return None, None, None
    start, end = segment_range
    indexes = [
        index for index in range(max(0, start), min(len(pairs), end + 1))
        if not (pairs[index] if isinstance(pairs[index], Mapping) else {}).get(
            "excluded")]
    if not indexes:
        return None, None, None
    done = sum(
        1 for index in indexes
        if str((pairs[index] if isinstance(pairs[index], Mapping) else {}).get(
            "target") or "").strip())
    total = len(indexes)
    return done, total, int(round(100 * done / total))


def _read_effective_concurrency(
    state: Mapping[str, Any],
    runtime: Mapping[str, Any],
    explicit: Optional[int],
) -> Optional[int]:
    batch_plan = _mapping(state.get("batch_plan"))
    runtime_plan = _mapping(runtime.get("batch_plan"))
    config = _pipeline_config(state, runtime)
    value = _first_int(
        explicit,
        state.get("effective_concurrency"),
        batch_plan.get("concurrency"),
        runtime.get("effective_concurrency"),
        runtime_plan.get("concurrency"),
        state.get("translation_concurrency"),
        config.get("translation_concurrency"),
        runtime.get("concurrency"),
    )
    if value is not None and value > 0:
        return value
    return None


def _read_batches(
    state: Mapping[str, Any],
    runtime: Mapping[str, Any],
    *,
    active_batches: Any = None,
    in_flight: Any = None,
) -> Tuple[Tuple[int, ...], bool]:
    runtime_progress = _mapping(runtime.get("stage_progress"))
    state_plan = _mapping(state.get("batch_plan"))
    runtime_plan = _mapping(runtime.get("batch_plan"))
    sources = (
        active_batches,
        in_flight,
        state.get("active_batches"),
        state.get("in_flight"),
        runtime.get("active_batches"),
        runtime.get("in_flight"),
        runtime_progress.get("in_flight"),
        state_plan.get("active_batches"),
        state_plan.get("in_flight"),
        runtime_plan.get("active_batches"),
        runtime_plan.get("in_flight"),
    )
    found = _has_any_sequence(*sources)
    values = _first_nonempty_sequence(*sources)
    return values, found


def _read_review_batches(
    state: Mapping[str, Any],
    runtime: Mapping[str, Any],
    *,
    review_in_flight: Any = None,
    review_active_batches: Any = None,
    runtime_progress_in_flight: Tuple[int, ...],
    active_roles: Sequence[str],
) -> Tuple[Tuple[int, ...], bool]:
    runtime_progress = _mapping(runtime.get("stage_progress"))
    phase = " ".join(str(runtime.get(key) or "").lower()
                     for key in ("stage", "stage_id", "operation", "operation_id",
                                 "phase", "phase_label"))
    review_phase = "review" in phase or ROLE_REVIEWER in active_roles
    sources = (
        review_in_flight,
        review_active_batches,
        state.get("review_in_flight"),
        state.get("review_active_batches"),
        state.get("active_review_batches"),
        runtime.get("review_in_flight"),
        runtime.get("review_active_batches"),
        runtime.get("active_review_batches"),
        runtime_progress.get("review_in_flight"),
        runtime_progress.get("review_active_batches"),
        runtime_progress_in_flight if review_phase else None,
    )
    found = _has_any_sequence(*sources)
    values = _first_nonempty_sequence(*sources)
    return values, found


def _read_review_enabled(
    state: Mapping[str, Any],
    runtime: Mapping[str, Any],
    review: Mapping[str, Any],
    explicit: Optional[bool],
) -> Optional[bool]:
    config = _pipeline_config(state, runtime)
    readiness = _mapping(review.get("readiness"))
    candidates = (
        explicit,
        state.get("enable_review"),
        config.get("enable_review"),
        state.get("translation_core_review_required"),
        runtime.get("enable_review"),
        readiness.get("required"),
        state.get("review_required"),
    )
    return _first_bool(*candidates)


def _read_review_max_in_flight(
    state: Mapping[str, Any],
    runtime: Mapping[str, Any],
    review: Mapping[str, Any],
    *,
    explicit: Optional[int],
    explicit_alias: Optional[int],
) -> Optional[int]:
    plan = _mapping(state.get("batch_plan"))
    runtime_plan = _mapping(runtime.get("batch_plan"))
    config = _pipeline_config(state, runtime)
    value = _first_int(
        explicit,
        explicit_alias,
        state.get("review_overlap_max_in_flight"),
        state.get("max_review_in_flight"),
        plan.get("review_overlap_in_flight_cap"),
        config.get("max_review_in_flight"),
        runtime.get("review_overlap_max_in_flight"),
        runtime.get("max_review_in_flight"),
        runtime_plan.get("review_overlap_in_flight_cap"),
        _mapping(runtime.get("pipeline_config")).get("max_review_in_flight"),
        review.get("review_overlap_max_in_flight"),
        review.get("max_review_in_flight"),
    )
    if value is None:
        return None
    return max(1, min(8, value))


def _read_work_order(
    state: Mapping[str, Any],
    runtime: Mapping[str, Any],
    summary: Mapping[str, Any],
    explicit_pending: Optional[bool],
    explicit_status: Optional[str],
) -> Tuple[Optional[bool], Optional[str]]:
    if explicit_pending is not None:
        return bool(explicit_pending), _text(explicit_status)
    status = _text(explicit_status)
    pending: Optional[bool] = None
    for key in ("work_order", "editorial_work_order", "pending_work_order",
                "approval_request", "work_order_request", "editorial_approval",
                "chief_approval"):
        raw = state.get(key)
        if raw is None:
            raw = runtime.get(key) if key in runtime else summary.get(key)
        if raw is None:
            continue
        if isinstance(raw, Mapping):
            status = _text(raw.get("status") or raw.get("state")
                           or raw.get("decision")) or status
            flag = _first_bool(raw.get("pending"), raw.get("required"),
                               raw.get("awaiting_approval"))
            if flag is not None:
                pending = flag
            if status:
                lowered = status.casefold()
                if lowered in _PENDING_APPROVAL_STATUSES:
                    pending = True
                elif lowered in _APPROVED_APPROVAL_STATUSES:
                    pending = False
            if pending is not None:
                break
        else:
            flag = _bool(raw)
            if flag is not None:
                pending = flag
                break
            text = _text(raw)
            if text:
                status = text
                lowered = text.casefold()
                if lowered in _PENDING_APPROVAL_STATUSES:
                    pending = True
                elif lowered in _APPROVED_APPROVAL_STATUSES:
                    pending = False
                if pending is not None:
                    break
    for key in ("pending_approval", "approval_required", "work_order_pending",
                "awaiting_approval"):
        for source in (state, runtime, summary):
            if key in source:
                flag = _bool(source.get(key))
                if flag is not None:
                    pending = flag
                    break
        if pending is not None:
            break
    if pending is None:
        for key in ("work_order_status", "approval_status",
                    "editorial_approval_status"):
            for source in (state, runtime, summary):
                text = _text(source.get(key))
                if not text:
                    continue
                status = text
                lowered = text.casefold()
                if lowered in _PENDING_APPROVAL_STATUSES:
                    pending = True
                elif lowered in _APPROVED_APPROVAL_STATUSES:
                    pending = False
                if pending is not None:
                    break
            if pending is not None:
                break
    if pending is None:
        runtime_status = _text(runtime.get("status") or summary.get("status")
                               or state.get("status")
                               or state.get("runtime_status"))
        label = _text(summary.get("status_label") or state.get("status_label"))
        stage = _text(runtime.get("stage") or state.get("stage"))
        if runtime_status == "waiting_manual" \
                or label in {"待术语确认", "待审批", "待总编审批"} \
                or (stage and ("approval" in stage.casefold()
                               or "work_order" in stage.casefold())):
            pending = True
            status = status or "pending"
        else:
            entries = state.get("glossary") or _mapping(
                state.get("glossary_frozen")).get("entries") or []
            has_pending_terms = any(
                isinstance(entry, Mapping)
                and str(entry.get("status") or "").lower() == "candidate"
                for entry in entries)
            if (state.get("stage") == "TERMS_PREPARED"
                    and state.get("quality_mode") and has_pending_terms
                    and not state.get("glossary_frozen")
                    and not state.get("quality_bypass")):
                pending = True
                status = status or "pending"
            elif runtime_status is not None or state:
                pending = False
    return pending, status


def _unresolved_findings(state: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    findings = state.get("findings")
    if not isinstance(findings, list):
        return []
    result = []
    for finding in findings:
        if not isinstance(finding, Mapping) or finding.get("resolved"):
            continue
        if str(finding.get("status") or "").lower() in {"resolved", "dismissed",
                                                         "stale"}:
            continue
        result.append(finding)
    return result


def _term_counts(state: Mapping[str, Any]) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    if not state:
        return None, None, None
    entries = state.get("glossary")
    if not isinstance(entries, list) or not entries:
        entries = _mapping(state.get("glossary_frozen")).get("entries")
    if not isinstance(entries, list):
        entries = []
    locked = sum(1 for entry in entries
                 if isinstance(entry, Mapping)
                 and str(entry.get("status") or "").lower() == "locked")
    pending = sum(1 for entry in entries
                  if isinstance(entry, Mapping)
                  and str(entry.get("status") or "").lower()
                  in {"candidate", "provisional"})
    conflicts = sum(
        1 for finding in _unresolved_findings(state)
        if str(finding.get("category") or "") == "terminology_consistency"
        or str(finding.get("type") or "") in {"glossary", "glossary_stale",
                                              "entity_conflict"})
    return locked, pending, conflicts


def _read_delivery_ready(
    state: Mapping[str, Any],
    delivery: Mapping[str, Any],
    explicit: Optional[bool],
) -> Optional[bool]:
    if explicit is not None:
        return bool(explicit)
    if delivery:
        if "can_deliver" in delivery and delivery.get("can_deliver") is not None:
            return bool(delivery.get("can_deliver"))
        if _text(delivery.get("status_label")) == "可以冻结交付":
            return True
        if str(delivery.get("delivery_status") or "") in {"final", "approved"}:
            return True
    if not state:
        return None
    if str(state.get("delivery_status") or "") in {"final", "approved"}:
        return True
    if not bool(state.get("p2_done")):
        return False
    try:
        readiness = _translation_evidence.translation_review_readiness(dict(state))
        review_required = bool(readiness.get("required"))
        review_ready = bool(readiness.get("ready"))
        blocking = _delivery.unresolved_blocking(dict(state))
        review_needed = _delivery.delivery_review_required(dict(state))
    except Exception:  # noqa: BLE001 - malformed legacy state still projects
        readiness = {}
        review_required = False
        review_ready = True
        blocking = []
        review_needed = {"required": False}
    validation = _mapping(state.get("delivery_validation"))
    validation_blocking = bool(validation.get("blocking"))
    return bool(
        not blocking
        and not review_needed.get("required")
        and not validation_blocking
        and (not review_required or review_ready)
    )


def _read_counts(
    state: Mapping[str, Any],
    review: Mapping[str, Any],
    delivery: Mapping[str, Any],
) -> Tuple[Optional[int], Optional[int], Optional[bool], Optional[bool], Optional[str]]:
    review_required: Optional[bool] = None
    review_ready: Optional[bool] = None
    review_status: Optional[str] = None
    blocking: Optional[int] = None
    must: Optional[int] = None
    if review:
        readiness = _mapping(review.get("readiness"))
        if "required" in readiness:
            review_required = bool(readiness.get("required"))
        if "ready" in readiness:
            review_ready = bool(readiness.get("ready"))
        review_status = _text(readiness.get("status"))
        queue_counts = _mapping(review.get("queue_counts"))
        progress = _mapping(review.get("progress"))
        group_counts = _mapping(review.get("group_counts"))
        if _int(queue_counts.get("blocking")) is not None:
            blocking = _int(queue_counts.get("blocking"))
        elif _int(progress.get("blocking")) is not None:
            blocking = _int(progress.get("blocking"))
        if _int(group_counts.get("must")) is not None:
            must = _int(group_counts.get("must"))
        elif blocking is not None:
            must = blocking
    if delivery:
        if blocking is None and _int(delivery.get("blocking_count")) is not None:
            blocking = _int(delivery.get("blocking_count"))
        if must is None and _int(delivery.get("blocking_count")) is not None:
            must = _int(delivery.get("blocking_count"))
    if state and (blocking is None or must is None or not review):
        try:
            state_blocking = len(_delivery.unresolved_blocking(dict(state)))
        except Exception:  # noqa: BLE001
            state_blocking = len([
                finding for finding in _unresolved_findings(state)
                if str(finding.get("severity") or "") == "blocking"])
        if blocking is None:
            blocking = state_blocking
        if must is None:
            must = max(state_blocking, len([
                finding for finding in _unresolved_findings(state)
                if str(finding.get("severity") or "") == "blocking"]))
        if not review:
            try:
                readiness = _translation_evidence.translation_review_readiness(
                    dict(state))
                review_required = bool(readiness.get("required"))
                review_ready = bool(readiness.get("ready"))
                review_status = _text(readiness.get("status"))
                if review_required and not review_ready:
                    must = max(must or 0,
                               len(readiness.get("blocking_finding_ids") or []))
            except Exception:  # noqa: BLE001
                pass
    return blocking, must, review_required, review_ready, review_status


def _read_failed(
    state: Mapping[str, Any],
    runtime: Mapping[str, Any],
    summary: Mapping[str, Any],
    explicit: Optional[bool],
    explicit_error: Optional[str],
) -> Tuple[Optional[bool], Optional[str], Optional[int]]:
    status = _text(runtime.get("status") or summary.get("status")
                   or state.get("status") or state.get("runtime_status"))
    failures = state.get("translation_failures")
    failure_rows = [row for row in failures if isinstance(row, Mapping)
                    and not row.get("recovered")] \
        if isinstance(failures, list) else []
    failed_batches = len(failure_rows) if isinstance(failures, list) else None
    if explicit is not None:
        failed = bool(explicit)
    elif status in _FAILED_RUNTIME_STATUSES:
        failed = True
    elif failure_rows:
        failed = True
    elif state or runtime or summary:
        failed = False
    else:
        failed = None
    raw_error = runtime.get("error")
    if isinstance(raw_error, Mapping):
        error = _text(raw_error.get("message") or raw_error.get("reason")
                      or raw_error.get("detail"))
    else:
        error = _text(raw_error)
    if not error and failure_rows:
        first = failure_rows[-1]
        error = _text(first.get("reason") or first.get("message")
                      or first.get("error"))
    if not error:
        error = _text(explicit_error or state.get("error")
                      or state.get("workflow_error") or summary.get("error"))
    if failed is False:
        error = None
    return failed, error, failed_batches


def _read_progress(
    state: Mapping[str, Any],
    runtime: Mapping[str, Any],
) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    progress = _mapping(runtime.get("stage_progress"))
    completed = _int(progress.get("completed"))
    total = _int(progress.get("total"))
    if completed is not None and total is not None and total > 0:
        return completed, total, int(round(100 * min(completed, total) / total))
    overall = runtime.get("overall_progress")
    if isinstance(overall, (int, float)) and not isinstance(overall, bool):
        value = float(overall)
        percent = int(round(value * 100)) if 0 <= value <= 1 else int(round(value))
        return None, None, max(0, min(100, percent))
    pairs = _state_pairs(state)
    if pairs:
        total_count = 0
        done = 0
        for raw_pair in pairs:
            pair = raw_pair if isinstance(raw_pair, Mapping) else {}
            if pair.get("excluded"):
                continue
            total_count += 1
            if str(pair.get("target") or "").strip():
                done += 1
        if total_count:
            return done, total_count, int(round(100 * done / total_count))
    return None, None, None


def _read_active_roles(
    runtime: Mapping[str, Any],
    state: Mapping[str, Any],
    role_events: Optional[Sequence[Any]],
) -> Tuple[str, ...]:
    roles: List[str] = []
    if runtime:
        try:
            for item in _role_events.active_roles(dict(runtime), dict(state)) or ():
                mapping = _mapping(item)
                role = _text(mapping.get("role"))
                if not role:
                    continue
                if role not in roles:
                    roles.append(role)
        except Exception:  # noqa: BLE001 - projection must stay total
            pass
    normalized = _normalized_role_events(role_events)
    for studio_role in _active_role_names(normalized):
        if studio_role not in roles:
            roles.append(studio_role)
    return tuple(roles)


_EVENT_FAILED_STATUSES = frozenset({
    "failed", "interrupted", "stalled",
})
_EVENT_REVIEW_STATUSES = frozenset({
    "needs_review", "rejected",
})
_EVENT_NEEDS_CHIEF_STATUSES = _EVENT_FAILED_STATUSES | _EVENT_REVIEW_STATUSES


@dataclass(frozen=True)
class StudioRoleEvent:
    """One real #943 RoleEvent normalized for studio seats (no fabrication)."""

    event_id: str = ""
    job_id: str = ""
    role: Optional[str] = None
    studio_role: Optional[str] = None
    operation: Optional[str] = None
    stage: Optional[str] = None
    status: Optional[str] = None
    section_id: Optional[str] = None
    batch: Optional[int] = None
    segment_ids: Tuple[int, ...] = ()
    reason: Optional[str] = None
    artifacts: Tuple[Dict[str, Any], ...] = ()
    handoff_from: Optional[str] = None
    handoff_to: Optional[str] = None
    timestamp: Optional[str] = None
    call_id: Optional[str] = None
    attempt: Optional[int] = None

    @property
    def is_active(self) -> bool:
        return self.status == _role_events.STATUS_RUNNING

    @property
    def needs_chief(self) -> bool:
        return (self.status or "") in _EVENT_NEEDS_CHIEF_STATUSES

    def __getitem__(self, key: str) -> Any:
        return self.as_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "job_id": self.job_id,
            "role": self.role,
            "studio_role": self.studio_role,
            "operation": self.operation,
            "stage": self.stage,
            "status": self.status,
            "section_id": self.section_id,
            "batch": self.batch,
            "segment_ids": list(self.segment_ids),
            "reason": self.reason,
            "artifacts": [dict(item) for item in self.artifacts],
            "handoff_from": self.handoff_from,
            "handoff_to": self.handoff_to,
            "timestamp": self.timestamp,
            "call_id": self.call_id,
            "attempt": self.attempt,
        }


def _event_field(event: Any, key: str, default: Any = None) -> Any:
    if isinstance(event, Mapping):
        return event.get(key, default)
    return getattr(event, key, default)


def _event_studio_role(role: Any, stage: Any, operation: Any) -> Optional[str]:
    value = str(role or "").strip().casefold()
    stage_text = str(stage or "").strip().casefold()
    op_text = str(operation or "").strip().casefold()
    if value in ("translator", "translate", "translation"):
        return ROLE_TRANSLATOR
    if value in ("reviewer", "review", "repairer", "repair"):
        return ROLE_REVIEWER
    if value in ("deliverer", "deliver", "delivery", "freeze"):
        return ROLE_DELIVERER
    if value in ("archivist", "details", "detail"):
        return ROLE_ARCHIVIST
    if value in ("terminologist", "terms", "glossary"):
        return ROLE_TERMINOLOGIST
    if value in ("chief", "chief_editor", "editor"):
        return ROLE_CHIEF
    if value in ("human", "") or not value:
        if stage_text == "deliver" or any(
                token in op_text for token in ("deliver", "freeze", "snapshot", "export")):
            return ROLE_DELIVERER
        if stage_text == "review" or any(
                token in op_text for token in ("review", "finding", "repair", "candidate")):
            return ROLE_REVIEWER
        if stage_text == "translate" or any(
                token in op_text for token in ("translation", "retry", "segment")):
            return ROLE_TRANSLATOR
        if any(token in op_text for token in ("term", "glossary")):
            return ROLE_TERMINOLOGIST
        if stage_text == "prepare" or any(
                token in op_text for token in ("prepare", "outline", "work_order", "detail", "style")):
            return ROLE_ARCHIVIST
    return None


def _normalize_role_event(event: Any) -> Optional[StudioRoleEvent]:
    if isinstance(event, StudioRoleEvent):
        return event
    if event is None:
        return None
    event_id = _text(_event_field(event, "event_id")) or ""
    job_id = _text(_event_field(event, "job_id")) or ""
    role = _text(_event_field(event, "role"))
    operation = _text(_event_field(event, "operation"))
    stage = _text(_event_field(event, "stage"))
    status_raw = _text(_event_field(event, "status"))
    status = status_raw.casefold() if status_raw else None
    section_id = _text(_event_field(event, "section_id"))
    batch = _int(_event_field(event, "batch"))
    segment_ids = tuple(
        index for index in (
            _int(item) for item in _sequence(_event_field(event, "segment_ids") or ())
        ) if index is not None and index >= 0
    )
    artifacts = tuple(
        dict(item) for item in _sequence(_event_field(event, "artifacts") or ())
        if isinstance(item, Mapping)
    )
    if not any((event_id, job_id, role, operation, stage, status,
                section_id, batch is not None, segment_ids, artifacts)):
        return None
    return StudioRoleEvent(
        event_id=event_id,
        job_id=job_id,
        role=role,
        studio_role=_event_studio_role(role, stage, operation),
        operation=operation,
        stage=stage,
        status=status,
        section_id=section_id,
        batch=batch,
        segment_ids=segment_ids,
        reason=_text(_event_field(event, "reason")),
        artifacts=artifacts,
        handoff_from=_text(_event_field(event, "handoff_from")),
        handoff_to=_text(_event_field(event, "handoff_to")),
        timestamp=_text(_event_field(event, "timestamp")),
        call_id=_text(_event_field(event, "call_id")),
        attempt=_int(_event_field(event, "attempt")),
    )


def _normalized_role_events(role_events: Optional[Sequence[Any]]) -> Tuple[StudioRoleEvent, ...]:
    result: List[StudioRoleEvent] = []
    for raw in role_events or ():
        event = _normalize_role_event(raw)
        if event is not None:
            result.append(event)
    return tuple(result)


def _event_groups(events: Sequence[StudioRoleEvent]) -> List[StudioRoleEvent]:
    """Latest event per real batch/event scope, in first-seen order."""
    groups: List[StudioRoleEvent] = []
    positions: Dict[Any, int] = {}
    for position, event in enumerate(events):
        if event.batch is not None:
            key: Any = ("batch", event.batch)
        elif event.event_id:
            key = ("event", event.event_id)
        else:
            key = ("position", position)
        if key in positions:
            groups[positions[key]] = event
        else:
            positions[key] = len(groups)
            groups.append(event)
    return groups


def _role_event_slots(
    events: Sequence[StudioRoleEvent],
    runtime_batches: Sequence[int],
    seat_total: int,
) -> List[Optional[StudioRoleEvent]]:
    """Map real events 1:1 onto existing seats; never invent a seat."""
    slots: List[Optional[StudioRoleEvent]] = [None] * max(0, seat_total)
    if seat_total <= 0:
        return slots
    runtime_count = min(len(runtime_batches), seat_total)
    occupied: set = set()
    remaining: List[StudioRoleEvent] = []
    for event in _event_groups(events):
        matched: Optional[int] = None
        if event.batch is not None:
            for slot in range(runtime_count):
                if runtime_batches[slot] == event.batch:
                    matched = slot
                    break
        if matched is not None:
            slots[matched] = event
            occupied.add(matched)
        else:
            remaining.append(event)
    for event in remaining:
        candidates = [
            slot for slot in range(seat_total)
            if slot not in occupied
            and (event.batch is None or slot >= runtime_count)
        ]
        if not candidates:
            continue
        slot = candidates[0]
        slots[slot] = event
        occupied.add(slot)
    return slots


def _active_role_names(events: Sequence[StudioRoleEvent]) -> List[str]:
    names: List[str] = []
    by_role: Dict[str, List[StudioRoleEvent]] = {}
    for event in events:
        if event.studio_role:
            by_role.setdefault(event.studio_role, []).append(event)
    for studio_role, role_events_list in by_role.items():
        for event in _event_groups(role_events_list):
            if event.status != _role_events.STATUS_RUNNING:
                continue
            name = event.role or studio_role
            if name not in names:
                names.append(name)
    return names


def _event_chief_hint(
    event: Optional[StudioRoleEvent],
    fallback_error: Optional[str] = None,
) -> Tuple[Tuple[str, Optional[str], Optional[int], str], Optional[str]]:
    if event is None:
        return _hint(HINT_NONE), None
    status = (event.status or "").casefold()
    reason = event.reason or fallback_error
    if status in _EVENT_FAILED_STATUSES:
        return _hint(HINT_FAILED, "失败", 1, "danger"), reason
    if status in _EVENT_REVIEW_STATUSES:
        return _hint(HINT_REVIEW_NEEDED, "待核", None, "warning"), reason
    return _hint(HINT_NONE), None


def _section_label_for_event(sections: Sequence[Mapping[str, Any]],
                             section_id: str) -> str:
    for section in sections:
        if str(section.get("section_id") or "") == section_id:
            return str(section.get("topic") or section_id)
    return section_id


def _details_with_role_event(
    details: Dict[str, Any],
    event: Optional[StudioRoleEvent],
    sections: Sequence[Mapping[str, Any]],
    pairs: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    if event is None:
        return details
    result = dict(details)
    segment_range = None
    if event.segment_ids:
        segment_range = (min(event.segment_ids), max(event.segment_ids))
    if segment_range is not None:
        result["segment_range"] = segment_range
        section_ids, chapter_range = _section_info_for_ranges(sections, segment_range)
        result["section_ids"] = section_ids
        result["chapter_range"] = chapter_range
        done, total, percent = _progress_for_ranges(pairs, segment_range)
        result["progress"] = percent
        result["progress_completed"] = done
        result["progress_total"] = total
    if event.section_id:
        label = _section_label_for_event(sections, event.section_id)
        ids = list(result.get("section_ids") or ())
        if event.section_id not in ids:
            ids.insert(0, event.section_id)
        result["section_ids"] = tuple(ids)
        if not result.get("chapter_range"):
            result["chapter_range"] = label
    return result


@dataclass(frozen=True)
class StudioSeat:
    """One real workstation seat in a studio zone."""

    seat_id: str
    zone: str
    role: str
    role_label: str = ""
    index: Optional[int] = None
    state: str = STATE_IDLE
    batches: Tuple[int, ...] = ()
    segment_range: Optional[Tuple[int, int]] = None
    section_ids: Tuple[str, ...] = ()
    chapter_range: Optional[str] = None
    progress: Optional[int] = None
    progress_completed: Optional[int] = None
    progress_total: Optional[int] = None
    hint_kind: str = HINT_NONE
    hint_text: Optional[str] = None
    hint_count: Optional[int] = None
    tone: str = "neutral"
    active: bool = False
    failure: Optional[str] = None
    locked_term_count: Optional[int] = None
    pending_term_count: Optional[int] = None
    model_label: Optional[str] = None
    role_event: Optional[StudioRoleEvent] = None

    @property
    def status(self) -> str:
        return self.state

    @property
    def batch(self) -> Optional[int]:
        return self.batches[0] if self.batches else None

    @property
    def batch_indexes(self) -> Tuple[int, ...]:
        return self.batches

    @property
    def chapters(self) -> Tuple[str, ...]:
        return self.section_ids

    @property
    def progress_ratio(self) -> Optional[float]:
        return None if self.progress is None else self.progress / 100.0

    @property
    def progress_percent(self) -> Optional[int]:
        return self.progress

    @property
    def batch_range(self) -> Optional[Tuple[int, int]]:
        return self.segment_range

    @property
    def bubble_kind(self) -> str:
        return self.hint_kind

    @property
    def hint_type(self) -> str:
        return self.hint_kind

    @property
    def bubble_type(self) -> str:
        return self.hint_kind

    @property
    def bubble_text(self) -> Optional[str]:
        return self.hint_text

    @property
    def bubble_count(self) -> Optional[int]:
        return self.hint_count

    @property
    def hint(self) -> Optional[str]:
        return self.hint_text or (None if self.hint_kind == HINT_NONE
                                  else self.hint_kind)

    @property
    def is_working(self) -> bool:
        return self.state == STATE_WORKING

    @property
    def is_idle(self) -> bool:
        return self.state == STATE_IDLE

    @property
    def is_needs_chief(self) -> bool:
        return self.state == STATE_NEEDS_CHIEF

    @property
    def latest_event(self) -> Optional[StudioRoleEvent]:
        return self.role_event

    @property
    def last_event(self) -> Optional[StudioRoleEvent]:
        return self.role_event


@dataclass(frozen=True)
class StudioZone:
    """One spatial zone and the real seats inside it."""

    key: str
    title: str
    seats: Tuple[StudioSeat, ...] = ()
    max_seats: Optional[int] = None
    overflow: int = 0
    overflow_badge: str = ""
    notice: str = ""
    enabled: Optional[bool] = None

    @property
    def seat_count(self) -> int:
        return len(self.seats)

    @property
    def count(self) -> int:
        return len(self.seats)

    @property
    def id(self) -> str:
        return self.key

    @property
    def name(self) -> str:
        return self.title

    @property
    def overflow_seats(self) -> int:
        return self.overflow

    @property
    def badge(self) -> str:
        return self.overflow_badge


@dataclass(frozen=True)
class StudioSnapshot:
    """Immutable projection consumed by the future Studio drawing layer."""

    job_id: str = ""
    status: Optional[str] = None
    stage: Optional[str] = None
    effective_concurrency: Optional[int] = None
    active_batches: Tuple[int, ...] = ()
    in_flight: Tuple[int, ...] = ()
    review_enabled: Optional[bool] = None
    review_disabled: Optional[bool] = None
    review_notice: str = ""
    review_overlap_enabled: Optional[bool] = None
    review_overlap_max_in_flight: Optional[int] = None
    review_in_flight: Tuple[int, ...] = ()
    review_required: Optional[bool] = None
    review_ready: Optional[bool] = None
    review_status: Optional[str] = None
    pending_approval: Optional[bool] = None
    work_order_status: Optional[str] = None
    must_review_count: Optional[int] = None
    blocking_count: Optional[int] = None
    delivery_ready: Optional[bool] = None
    delivery_blocked: Optional[bool] = None
    failed: Optional[bool] = None
    failed_batches: Optional[int] = None
    error: Optional[str] = None
    overall_progress: Optional[int] = None
    overall_progress_completed: Optional[int] = None
    overall_progress_total: Optional[int] = None
    locked_terms: Optional[int] = None
    pending_terms: Optional[int] = None
    term_conflicts: Optional[int] = None
    zones: Tuple[StudioZone, ...] = ()
    seats: Tuple[StudioSeat, ...] = ()
    markers: Tuple[str, ...] = ()
    notices: Tuple[str, ...] = ()
    active_roles: Tuple[str, ...] = ()
    role_events: Tuple[StudioRoleEvent, ...] = ()
    missing_fields: Tuple[str, ...] = ()

    def _zone(self, key: str) -> Optional[StudioZone]:
        return next((zone for zone in self.zones if zone.key == key), None)

    @property
    def planning_zone(self) -> Optional[StudioZone]:
        return self._zone(ZONE_PLANNING)

    @property
    def translator_zone(self) -> Optional[StudioZone]:
        return self._zone(ZONE_TRANSLATORS)

    @property
    def reviewer_zone(self) -> Optional[StudioZone]:
        return self._zone(ZONE_REVIEWERS)

    @property
    def delivery_zone(self) -> Optional[StudioZone]:
        return self._zone(ZONE_DELIVERY)

    @property
    def chief_zone(self) -> Optional[StudioZone]:
        return self._zone(ZONE_CHIEF)

    @property
    def planning_seats(self) -> Tuple[StudioSeat, ...]:
        zone = self.planning_zone
        return zone.seats if zone else ()

    @property
    def translator_seats(self) -> Tuple[StudioSeat, ...]:
        zone = self.translator_zone
        return zone.seats if zone else ()

    @property
    def reviewer_seats(self) -> Tuple[StudioSeat, ...]:
        zone = self.reviewer_zone
        return zone.seats if zone else ()

    @property
    def delivery_seats(self) -> Tuple[StudioSeat, ...]:
        zone = self.delivery_zone
        return zone.seats if zone else ()

    @property
    def chief_seat(self) -> Optional[StudioSeat]:
        zone = self.chief_zone
        return zone.seats[0] if zone and zone.seats else None

    @property
    def planning_seat_count(self) -> int:
        return len(self.planning_seats)

    @property
    def delivery_seat_count(self) -> int:
        return len(self.delivery_seats)

    @property
    def chief_seat_count(self) -> int:
        return 1 if self.chief_seat is not None else 0

    @property
    def seat_count(self) -> int:
        return len(self.seats)

    @property
    def translator_seat_count(self) -> int:
        return len(self.translator_seats)

    @property
    def reviewer_seat_count(self) -> int:
        return len(self.reviewer_seats)

    @property
    def translator_count(self) -> int:
        return self.translator_seat_count

    @property
    def reviewer_count(self) -> int:
        return self.reviewer_seat_count

    @property
    def planning_count(self) -> int:
        return self.planning_seat_count

    @property
    def delivery_count(self) -> int:
        return self.delivery_seat_count

    @property
    def chief_count(self) -> int:
        return self.chief_seat_count

    @property
    def overflow_seats(self) -> int:
        zone = self.translator_zone
        return zone.overflow if zone else 0

    @property
    def translator_overflow(self) -> int:
        return self.overflow_seats

    @property
    def working_seats(self) -> Tuple[StudioSeat, ...]:
        return tuple(seat for seat in self.seats if seat.state == STATE_WORKING)

    @property
    def idle_seats(self) -> Tuple[StudioSeat, ...]:
        return tuple(seat for seat in self.seats if seat.state == STATE_IDLE)

    @property
    def needs_chief_seats(self) -> Tuple[StudioSeat, ...]:
        return tuple(seat for seat in self.seats
                     if seat.state == STATE_NEEDS_CHIEF)

    @property
    def zones_by_key(self) -> Mapping[str, StudioZone]:
        return MappingProxyType({zone.key: zone for zone in self.zones})

    @property
    def zone_map(self) -> Mapping[str, StudioZone]:
        return self.zones_by_key

    @property
    def planning(self) -> Optional[StudioZone]:
        return self.planning_zone

    @property
    def translators(self) -> Optional[StudioZone]:
        return self.translator_zone

    @property
    def reviewers(self) -> Optional[StudioZone]:
        return self.reviewer_zone

    @property
    def delivery(self) -> Optional[StudioZone]:
        return self.delivery_zone

    @property
    def chief(self) -> Optional[StudioZone]:
        return self.chief_zone

    @property
    def needs_chief(self) -> bool:
        return bool(self.needs_chief_seats)

    @property
    def review_disabled_notice(self) -> str:
        return self.review_notice

    def zone(self, key: str) -> Optional[StudioZone]:
        return self._zone(key)

    def get_zone(self, key: str) -> Optional[StudioZone]:
        return self._zone(key)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "stage": self.stage,
            "effective_concurrency": self.effective_concurrency,
            "active_batches": list(self.active_batches),
            "in_flight": list(self.in_flight),
            "review_enabled": self.review_enabled,
            "review_disabled": self.review_disabled,
            "review_notice": self.review_notice,
            "review_overlap_enabled": self.review_overlap_enabled,
            "review_overlap_max_in_flight": self.review_overlap_max_in_flight,
            "review_in_flight": list(self.review_in_flight),
            "review_required": self.review_required,
            "review_ready": self.review_ready,
            "review_status": self.review_status,
            "pending_approval": self.pending_approval,
            "work_order_status": self.work_order_status,
            "must_review_count": self.must_review_count,
            "blocking_count": self.blocking_count,
            "delivery_ready": self.delivery_ready,
            "delivery_blocked": self.delivery_blocked,
            "failed": self.failed,
            "failed_batches": self.failed_batches,
            "error": self.error,
            "overall_progress": self.overall_progress,
            "overall_progress_completed": self.overall_progress_completed,
            "overall_progress_total": self.overall_progress_total,
            "locked_terms": self.locked_terms,
            "pending_terms": self.pending_terms,
            "term_conflicts": self.term_conflicts,
            "markers": list(self.markers),
            "notices": list(self.notices),
            "active_roles": list(self.active_roles),
            "role_events": [event.as_dict() for event in self.role_events],
            "missing_fields": list(self.missing_fields),
            "zones": [
                {
                    "key": zone.key,
                    "title": zone.title,
                    "max_seats": zone.max_seats,
                    "overflow": zone.overflow,
                    "overflow_badge": zone.overflow_badge,
                    "notice": zone.notice,
                    "enabled": zone.enabled,
                    "seats": [
                        {
                            "seat_id": seat.seat_id,
                            "zone": seat.zone,
                            "role": seat.role,
                            "role_label": seat.role_label,
                            "index": seat.index,
                            "state": seat.state,
                            "batches": list(seat.batches),
                            "segment_range": (list(seat.segment_range)
                                              if seat.segment_range else None),
                            "section_ids": list(seat.section_ids),
                            "chapter_range": seat.chapter_range,
                            "progress": seat.progress,
                            "progress_completed": seat.progress_completed,
                            "progress_total": seat.progress_total,
                            "hint_kind": seat.hint_kind,
                            "hint_text": seat.hint_text,
                            "hint_count": seat.hint_count,
                            "tone": seat.tone,
                            "active": seat.active,
                            "failure": seat.failure,
                            "locked_term_count": seat.locked_term_count,
                            "pending_term_count": seat.pending_term_count,
                            "model_label": seat.model_label,
                            "role_event": (seat.role_event.as_dict()
                                           if seat.role_event is not None else None),
                        }
                        for seat in zone.seats
                    ],
                }
                for zone in self.zones
            ],
        }

    def to_dict(self) -> Dict[str, Any]:
        return self.as_dict()

    def __getitem__(self, key: str) -> Any:
        if key in self.__dataclass_fields__:
            return getattr(self, key)
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


def _seat_state(active: bool, needs_chief: bool) -> str:
    if needs_chief:
        return STATE_NEEDS_CHIEF
    return STATE_WORKING if active else STATE_IDLE


def _hint(kind: str, text: Optional[str] = None,
          count: Optional[int] = None, tone: str = "neutral") -> Tuple[str, Optional[str], Optional[int], str]:
    return kind, text, count, tone


def _active_prep_stage(runtime: Mapping[str, Any],
                       active_roles: Sequence[str]) -> bool:
    status = _text(runtime.get("status"))
    if status not in _ACTIVE_RUNTIME_STATUSES:
        return False
    if (ROLE_TRANSLATOR in active_roles or ROLE_REVIEWER in active_roles
            or "repairer" in active_roles):
        return False
    text = " ".join(str(runtime.get(key) or "").lower() for key in (
        "stage", "stage_id", "operation", "operation_id", "phase"))
    return any(token in text for token in (
        "prepare", "preparation", "profile", "understanding", "document_processing",
        "ocr", "cleanup", "import", "terms", "terminology", "glossary"))


def build_studio_snapshot(
    state: Optional[Mapping[str, Any]] = None,
    runtime: Optional[Mapping[str, Any]] = None,
    review: Optional[Mapping[str, Any]] = None,
    delivery: Optional[Mapping[str, Any]] = None,
    *,
    summary: Optional[Mapping[str, Any]] = None,
    role_events: Optional[Sequence[Any]] = None,
    job_id: Optional[str] = None,
    effective_concurrency: Optional[int] = None,
    active_batches: Any = None,
    in_flight: Any = None,
    review_enabled: Optional[bool] = None,
    review_overlap_max_in_flight: Optional[int] = None,
    review_max_in_flight: Optional[int] = None,
    review_in_flight: Any = None,
    review_active_batches: Any = None,
    pending_approval: Optional[bool] = None,
    work_order_status: Optional[str] = None,
    must_review_count: Optional[int] = None,
    blocking_count: Optional[int] = None,
    delivery_ready: Optional[bool] = None,
    failed: Optional[bool] = None,
    error: Optional[str] = None,
) -> StudioSnapshot:
    """Project the engine's real state into an immutable :class:`StudioSnapshot`."""
    state_map = state if isinstance(state, Mapping) else {}
    runtime_map = _normalize_runtime(
        runtime if runtime is not None else state_map.get("runtime"))
    review_map = review if isinstance(review, Mapping) else {}
    delivery_map = delivery if isinstance(delivery, Mapping) else {}
    summary_map = summary if isinstance(summary, Mapping) else {}
    config = _pipeline_config(state_map, runtime_map)
    missing: List[str] = []

    resolved_job_id = (_text(job_id) or _text(state_map.get("job_id"))
                       or _text(summary_map.get("job_id"))
                       or _text(runtime_map.get("job_id")) or "")
    status = _text(runtime_map.get("status") or summary_map.get("status")
                   or state_map.get("status")
                   or state_map.get("runtime_status"))
    stage = _text(runtime_map.get("stage") or runtime_map.get("stage_id")
                  or state_map.get("stage"))

    concurrency = _read_effective_concurrency(
        state_map, runtime_map, effective_concurrency)
    if concurrency is None:
        missing.append("effective_concurrency")
    batches, batches_found = _read_batches(
        state_map, runtime_map, active_batches=active_batches,
        in_flight=in_flight)
    if not batches_found:
        missing.append("active_batches")

    review_enabled_value = _read_review_enabled(
        state_map, runtime_map, review_map, review_enabled)
    if review_enabled_value is None:
        missing.append("review_enabled")
    review_disabled = (None if review_enabled_value is None
                       else not review_enabled_value)
    review_cap = _read_review_max_in_flight(
        state_map, runtime_map, review_map,
        explicit=review_overlap_max_in_flight,
        explicit_alias=review_max_in_flight)
    if review_cap is None:
        missing.append("review_overlap_max_in_flight")
    effective_review_cap = review_cap
    if review_enabled_value and effective_review_cap is None:
        effective_review_cap = _DEFAULT_REVIEW_IN_FLIGHT
    review_overlap_enabled = _first_bool(
        _mapping(state_map.get("batch_plan")).get("review_overlap_enabled"),
        config.get("review_overlap"), config.get("review_overlap_enabled"),
        runtime_map.get("review_overlap_enabled"))
    normalized_events = _normalized_role_events(role_events)
    events_by_role: Dict[str, List[StudioRoleEvent]] = {}
    for event in normalized_events:
        if event.studio_role:
            events_by_role.setdefault(event.studio_role, []).append(event)
    active_roles = _read_active_roles(runtime_map, state_map, role_events)
    review_batches, review_batches_found = _read_review_batches(
        state_map, runtime_map, review_in_flight=review_in_flight,
        review_active_batches=review_active_batches,
        runtime_progress_in_flight=batches,
        active_roles=active_roles)
    if not review_batches_found and review_enabled_value:
        missing.append("review_in_flight")

    pending_value, work_status = _read_work_order(
        state_map, runtime_map, summary_map, pending_approval,
        work_order_status)
    if pending_value is None:
        missing.append("pending_approval")

    blocking_value, must_value, review_required, review_ready, review_status = \
        _read_counts(state_map, review_map, delivery_map)
    if blocking_count is not None:
        blocking_value = max(0, int(blocking_count))
    if must_review_count is not None:
        must_value = max(0, int(must_review_count))
    if blocking_value is None:
        missing.append("blocking_count")
    if must_value is None:
        missing.append("must_review_count")

    delivery_ready_value = _read_delivery_ready(
        state_map, delivery_map, delivery_ready)
    if delivery_ready_value is None:
        missing.append("delivery_ready")
    delivery_blocked = None
    if delivery_ready_value is not None:
        delivery_blocked = bool(
            not delivery_ready_value
            and (state_map.get("p2_done") or bool(review_required))
            and ((blocking_value or 0) > 0 or (must_value or 0) > 0))

    failed_value, error_text, failed_batches = _read_failed(
        state_map, runtime_map, summary_map, failed, error)
    if failed_value is None:
        missing.append("failed")

    progress_completed, progress_total, overall_progress = _read_progress(
        state_map, runtime_map)
    locked_terms, pending_terms, term_conflicts = _term_counts(state_map)

    sections = _sections(state_map)
    pairs = _state_pairs(state_map)
    total_segments = len(pairs) or len(_state_paras(state_map))
    batch_plan = _mapping(state_map.get("batch_plan"))
    explicit_batch_ranges = _batch_ranges_from_value(
        state_map.get("batch_ranges") or batch_plan.get("batch_ranges"))
    batch_size = _first_int(batch_plan.get("batch_size"),
                            state_map.get("batch_size"))
    zero_based = bool(batches and 0 in batches)

    runtime_progress = _mapping(runtime_map.get("stage_progress"))
    stage_completed = _int(runtime_progress.get("completed"))
    stage_total = _int(runtime_progress.get("total"))

    def _range_for(batch_values: Tuple[int, ...]) -> Optional[Tuple[int, int]]:
        ranges = [
            _batch_segment_range(
                batch, explicit_ranges=explicit_batch_ranges,
                batch_size=batch_size, total_segments=total_segments,
                zero_based=zero_based)
            for batch in batch_values]
        ranges = [item for item in ranges if item is not None]
        if not ranges:
            return None
        return (min(item[0] for item in ranges),
                max(item[1] for item in ranges))

    def _seat_details(batch_values: Tuple[int, ...], *,
                      active: bool) -> Dict[str, Any]:
        segment_range = _range_for(batch_values)
        section_ids, chapter_range = _section_info_for_ranges(
            sections, segment_range)
        done, total, percent = _progress_for_ranges(pairs, segment_range)
        if percent is None and active and stage_total and stage_total > 0 \
                and stage_completed is not None:
            done = stage_completed
            total = stage_total
            percent = int(round(100 * min(done, total) / total))
        return {
            "segment_range": segment_range,
            "section_ids": section_ids,
            "chapter_range": chapter_range,
            "progress": percent,
            "progress_completed": done,
            "progress_total": total,
        }

    def _make_seat(zone: str, role: str, index: Optional[int], *,
                   active: bool, needs_chief: bool, hint: Tuple[str, Optional[str], Optional[int], str],
                   batches_value: Tuple[int, ...] = (),
                   failure: Optional[str] = None,
                   locked_term_count: Optional[int] = None,
                   pending_term_count: Optional[int] = None,
                   model_label: Optional[str] = None,
                   role_event: Optional[StudioRoleEvent] = None) -> StudioSeat:
        details = _seat_details(batches_value, active=active)
        details = _details_with_role_event(details, role_event, sections, pairs)
        state_value = _seat_state(active, needs_chief)
        return StudioSeat(
            seat_id=f"{zone}:{role}" + (f":{index}" if index is not None else ""),
            zone=zone,
            role=role,
            role_label=ROLE_LABELS.get(role, role),
            index=index,
            state=state_value,
            batches=batches_value,
            segment_range=details["segment_range"],
            section_ids=details["section_ids"],
            chapter_range=details["chapter_range"],
            progress=details["progress"],
            progress_completed=details["progress_completed"],
            progress_total=details["progress_total"],
            hint_kind=hint[0],
            hint_text=hint[1],
            hint_count=hint[2],
            tone=hint[3],
            active=bool(active),
            failure=failure,
            locked_term_count=locked_term_count,
            pending_term_count=pending_term_count,
            model_label=model_label,
            role_event=role_event,
        )

    active_role_set = set(active_roles)
    translator_active_role = bool(
        active_role_set & {ROLE_TRANSLATOR, "translate"})
    reviewer_active_role = bool(
        active_role_set & {ROLE_REVIEWER, "repairer", "review"})
    delivery_active_role = bool(
        active_role_set & {ROLE_DELIVERER, "deliver"})
    prep_active = _active_prep_stage(runtime_map, active_roles)

    # --- planning & terminology: fixed 2 seats --------------------------------
    arch_events = events_by_role.get(ROLE_ARCHIVIST, [])
    arch_event = arch_events[-1] if arch_events else None
    arch_event_hint, arch_event_failure = _event_chief_hint(arch_event, error_text)
    arch_event_active = bool(arch_event and arch_event.status == _role_events.STATUS_RUNNING)
    archivist_needs_chief = bool(pending_value) or (
        bool(failed_value) and prep_active) or arch_event_hint[0] != HINT_NONE
    archivist_active = bool(prep_active or arch_event_active)
    if archivist_needs_chief:
        if failed_value:
            archivist_hint = _hint(HINT_FAILED, "失败", 1, "danger")
        elif arch_event_hint[0] == HINT_FAILED:
            archivist_hint = arch_event_hint
        elif pending_value:
            archivist_hint = _hint(HINT_PENDING_APPROVAL, "待审批", 1, "warning")
        elif arch_event_hint[0] != HINT_NONE:
            archivist_hint = arch_event_hint
        else:
            archivist_hint = _hint(HINT_NONE)
    else:
        archivist_hint = _hint(HINT_NONE)
    archivist = _make_seat(
        ZONE_PLANNING, ROLE_ARCHIVIST, 1,
        active=archivist_active,
        needs_chief=archivist_needs_chief,
        hint=archivist_hint,
        failure=(error_text if failed_value and archivist_needs_chief
                 else arch_event_failure if arch_event_hint[0] == HINT_FAILED else None),
        role_event=arch_event,
    )

    term_events = events_by_role.get(ROLE_TERMINOLOGIST, [])
    term_event = term_events[-1] if term_events else None
    term_event_hint, term_event_failure = _event_chief_hint(term_event, error_text)
    term_event_active = bool(term_event and term_event.status == _role_events.STATUS_RUNNING)
    term_needs_chief = (bool(term_conflicts and term_conflicts > 0)
                        or bool(pending_value)
                        or bool(pending_terms and term_event_hint[0] != HINT_NONE)
                        or term_event_hint[0] != HINT_NONE)
    term_active = bool(prep_active or term_event_active)
    if failed_value and term_needs_chief:
        term_hint = _hint(HINT_FAILED, "失败", 1, "danger")
    elif term_event_hint[0] == HINT_FAILED:
        term_hint = term_event_hint
    elif term_conflicts and term_conflicts > 0:
        term_hint = _hint(HINT_TERMS_CONFLICT, "待确认", term_conflicts, "warning")
    elif pending_value:
        term_hint = _hint(HINT_PENDING_APPROVAL, "待审批", 1, "warning")
    elif term_event_hint[0] != HINT_NONE:
        term_hint = term_event_hint
    elif pending_terms:
        term_hint = _hint(HINT_TERMS_PENDING, "待确认", pending_terms, "warning")
    elif locked_terms:
        term_hint = _hint(HINT_TERMS_LOCKED, "已锁定", locked_terms, "success")
    else:
        term_hint = _hint(HINT_NONE)
    terminologist = _make_seat(
        ZONE_PLANNING, ROLE_TERMINOLOGIST, 2,
        active=term_active,
        needs_chief=term_needs_chief,
        hint=term_hint,
        locked_term_count=locked_terms,
        pending_term_count=pending_terms,
        failure=(error_text if failed_value and term_needs_chief
                 else term_event_failure if term_event_hint[0] == HINT_FAILED else None),
        role_event=term_event,
    )
    planning_zone = StudioZone(
        key=ZONE_PLANNING, title=ZONE_TITLES[ZONE_PLANNING],
        seats=(archivist, terminologist), max_seats=PLANNING_SEATS)

    # --- translators: 1–6 visible seats, 1:1 to effective_concurrency ----------
    seat_total = min(
        max(1, concurrency if concurrency is not None else 1),
        TRANSLATOR_MAX_SEATS)
    overflow = max(0, (concurrency or 1) - TRANSLATOR_MAX_SEATS)
    overflow_badge = f"+{overflow} 席" if overflow else ""
    translator_active_batches = batches[:seat_total]
    translator_events = events_by_role.get(ROLE_TRANSLATOR, [])
    translator_slots = _role_event_slots(
        translator_events, translator_active_batches, seat_total)
    runtime_translator_count = len(translator_active_batches)
    runtime_translator_role = bool(
        translator_active_role and not translator_active_batches)
    translator_seats: List[StudioSeat] = []
    for slot in range(seat_total):
        event = translator_slots[slot]
        event_hint, event_failure = _event_chief_hint(event, error_text)
        event_active = bool(event and event.status == _role_events.STATUS_RUNNING)
        active = bool(
            slot < runtime_translator_count
            or event_active
            or (slot == 0 and runtime_translator_role))
        batch_values: Tuple[int, ...] = ()
        if slot < runtime_translator_count:
            batch_values = (translator_active_batches[slot],)
        if event is not None and event.batch is not None \
                and event.batch not in batch_values:
            batch_values = tuple(sorted(batch_values + (event.batch,)))
        needs_chief = bool(failed_value and active) or event_hint[0] != HINT_NONE
        if needs_chief:
            if failed_value:
                hint = _hint(HINT_FAILED, "失败", 1, "danger")
            elif event_hint[0] != HINT_NONE:
                hint = event_hint
            else:
                hint = _hint(HINT_FAILED, "失败", 1, "danger")
        else:
            hint = _hint(HINT_NONE)
        translator_seats.append(_make_seat(
            ZONE_TRANSLATORS, ROLE_TRANSLATOR, slot + 1,
            active=active, needs_chief=needs_chief, hint=hint,
            batches_value=batch_values,
            failure=(error_text if failed_value and needs_chief
                     else event_failure if event_hint[0] == HINT_FAILED else None),
            role_event=event,
        ))
    translator_zone = StudioZone(
        key=ZONE_TRANSLATORS, title=ZONE_TITLES[ZONE_TRANSLATORS],
        seats=tuple(translator_seats), max_seats=TRANSLATOR_MAX_SEATS,
        overflow=overflow, overflow_badge=overflow_badge)

    # --- reviewers: 0–4 seats, 0 and marker when review disabled --------------
    review_notice = ""
    reviewer_events = events_by_role.get(ROLE_REVIEWER, [])
    reviewer_slot_events = reviewer_events
    if review_enabled_value is False:
        # Disabled review stays empty unless a real active/blocked reviewer
        # RoleEvent proves an actual workstation right now.
        traced = [
            event for event in _event_groups(reviewer_events)
            if event.status == _role_events.STATUS_RUNNING or event.needs_chief
        ]
        if not traced:
            reviewer_total = 0
            reviewer_slot_events = []
            review_notice = REVIEW_DISABLED_NOTICE
        else:
            reviewer_total = min(len(traced), REVIEWER_MAX_SEATS)
            reviewer_slot_events = traced
    elif review_enabled_value:
        review_cap_value = (effective_review_cap
                            if effective_review_cap is not None
                            else _DEFAULT_REVIEW_IN_FLIGHT)
        reviewer_total = min(max(1, review_cap_value), REVIEWER_MAX_SEATS)
    else:
        # Review mode unknown: never invent reviewer headcount without events.
        reviewer_total = min(len(_event_groups(reviewer_events)),
                             REVIEWER_MAX_SEATS)
    if reviewer_total > 0:
        runtime_review_batches = review_batches[:reviewer_total]
        review_slots_events = _role_event_slots(
            reviewer_slot_events, runtime_review_batches, reviewer_total)
        runtime_review_count = len(runtime_review_batches)
        runtime_review_role = bool(
            reviewer_active_role and not runtime_review_batches)
        reviewer_list: List[StudioSeat] = []
        review_blocking = (blocking_value or 0) > 0
        review_must = (must_value or 0) > 0
        for slot in range(reviewer_total):
            event = review_slots_events[slot]
            event_hint, event_failure = _event_chief_hint(event, error_text)
            event_active = bool(event and event.status == _role_events.STATUS_RUNNING)
            active = bool(
                slot < runtime_review_count
                or event_active
                or (slot == 0 and runtime_review_role))
            batch_values: Tuple[int, ...] = ()
            if slot < runtime_review_count:
                batch_values = (runtime_review_batches[slot],)
            if event is not None and event.batch is not None \
                    and event.batch not in batch_values:
                batch_values = tuple(sorted(batch_values + (event.batch,)))
            needs_chief = bool(
                slot == 0 and (review_blocking or review_must or failed_value)
            ) or event_hint[0] != HINT_NONE
            if needs_chief:
                if failed_value or event_hint[0] == HINT_FAILED:
                    hint = _hint(HINT_FAILED, "失败", 1, "danger")
                elif review_blocking:
                    hint = _hint(HINT_BLOCKING, "待核", blocking_value, "danger")
                elif review_must:
                    hint = _hint(HINT_REVIEW_NEEDED, "待核", must_value, "warning")
                elif event_hint[0] != HINT_NONE:
                    hint = event_hint
                else:
                    hint = _hint(HINT_REVIEW_NEEDED, "待核", None, "warning")
            else:
                hint = _hint(HINT_NONE)
            reviewer_list.append(_make_seat(
                ZONE_REVIEWERS, ROLE_REVIEWER, slot + 1,
                active=active, needs_chief=needs_chief, hint=hint,
                batches_value=batch_values,
                failure=(error_text if failed_value and needs_chief
                         else event_failure if event_hint[0] == HINT_FAILED else None),
                role_event=event,
            ))
        reviewer_seats = tuple(reviewer_list)
    else:
        reviewer_seats = ()
    reviewer_zone = StudioZone(
        key=ZONE_REVIEWERS, title=ZONE_TITLES[ZONE_REVIEWERS],
        seats=reviewer_seats, max_seats=REVIEWER_MAX_SEATS,
        notice=review_notice, enabled=review_enabled_value)

    # --- delivery: 1 seat -----------------------------------------------------
    deliver_events = events_by_role.get(ROLE_DELIVERER, [])
    deliver_event = deliver_events[-1] if deliver_events else None
    deliver_event_hint, deliver_event_failure = _event_chief_hint(
        deliver_event, error_text)
    deliver_event_active = bool(
        deliver_event and deliver_event.status == _role_events.STATUS_RUNNING)
    delivery_working = bool(
        delivery_ready_value or delivery_active_role or deliver_event_active)
    delivery_needs_chief = bool(
        delivery_blocked or failed_value
        or deliver_event_hint[0] != HINT_NONE)
    if delivery_needs_chief and (failed_value or deliver_event_hint[0] == HINT_FAILED):
        delivery_hint = _hint(HINT_FAILED, "失败", 1, "danger")
    elif delivery_blocked:
        delivery_hint = _hint(HINT_DELIVERY_BLOCKED, "交付阻断",
                              blocking_value or must_value, "warning")
    elif deliver_event_hint[0] != HINT_NONE:
        delivery_hint = deliver_event_hint
    elif delivery_ready_value:
        delivery_hint = _hint(HINT_DELIVERY_READY, "可交付", None, "success")
    else:
        delivery_hint = _hint(HINT_NONE)
    deliverer = _make_seat(
        ZONE_DELIVERY, ROLE_DELIVERER, 1,
        active=delivery_working,
        needs_chief=delivery_needs_chief, hint=delivery_hint,
        failure=(error_text if failed_value and delivery_needs_chief
                 else deliver_event_failure
                 if deliver_event_hint[0] == HINT_FAILED else None),
        role_event=deliver_event,
    )
    delivery_zone = StudioZone(
        key=ZONE_DELIVERY, title=ZONE_TITLES[ZONE_DELIVERY],
        seats=(deliverer,), max_seats=DELIVERY_SEATS)

    # --- chief desk: 1 seat ---------------------------------------------------
    all_seats_so_far = (
        archivist, terminologist, *translator_seats,
        *reviewer_seats, deliverer)
    event_chief_hint = _hint(HINT_NONE)
    event_chief_failure = None
    for seat in all_seats_so_far:
        if seat.role_event is None:
            continue
        hint_item, failure_item = _event_chief_hint(seat.role_event, error_text)
        if hint_item[0] == HINT_FAILED:
            event_chief_hint = hint_item
            event_chief_failure = failure_item
            break
        if hint_item[0] != HINT_NONE and event_chief_hint[0] == HINT_NONE:
            event_chief_hint = hint_item
            event_chief_failure = failure_item
    chief_needs_chief = bool(
        pending_value or failed_value
        or (blocking_value or 0) > 0 or (must_value or 0) > 0
        or delivery_blocked or event_chief_hint[0] != HINT_NONE)
    if chief_needs_chief:
        if failed_value:
            chief_hint = _hint(HINT_FAILED, "失败", 1, "danger")
        elif pending_value:
            chief_hint = _hint(HINT_PENDING_APPROVAL, "待审批", 1, "warning")
        elif (blocking_value or 0) > 0:
            chief_hint = _hint(HINT_BLOCKING, "待核", blocking_value, "danger")
        elif (must_value or 0) > 0:
            chief_hint = _hint(HINT_REVIEW_NEEDED, "待核", must_value, "warning")
        elif delivery_blocked:
            chief_hint = _hint(HINT_DELIVERY_BLOCKED, "交付阻断",
                               blocking_value or must_value, "warning")
        else:
            chief_hint = event_chief_hint
    elif delivery_ready_value:
        chief_hint = _hint(HINT_DELIVERY_READY, "可交付", None, "success")
    else:
        chief_hint = _hint(HINT_NONE)
    chief = _make_seat(
        ZONE_CHIEF, ROLE_CHIEF, None,
        active=False,
        needs_chief=chief_needs_chief,
        hint=chief_hint,
        failure=(error_text if failed_value and chief_needs_chief
                 else event_chief_failure),
    )
    chief_zone = StudioZone(
        key=ZONE_CHIEF, title=ZONE_TITLES[ZONE_CHIEF],
        seats=(chief,), max_seats=CHIEF_SEATS)

    zones = (planning_zone, translator_zone, reviewer_zone,
             delivery_zone, chief_zone)
    seats = tuple(seat for zone in zones for seat in zone.seats)

    markers: List[str] = []
    notices: List[str] = []
    if review_enabled_value is False:
        markers.append("review_disabled")
        notices.append(REVIEW_DISABLED_NOTICE)
    if pending_value:
        markers.append("pending_approval")
    if failed_value:
        markers.append("failed")
    if (blocking_value or 0) > 0:
        markers.append("blocking")
    elif (must_value or 0) > 0:
        markers.append("review_needed")
    if delivery_blocked:
        markers.append("delivery_blocked")
    if delivery_ready_value:
        markers.append("delivery_ready")

    return StudioSnapshot(
        job_id=resolved_job_id,
        status=status,
        stage=stage,
        effective_concurrency=concurrency,
        active_batches=batches,
        in_flight=batches,
        review_enabled=review_enabled_value,
        review_disabled=review_disabled,
        review_notice=review_notice,
        review_overlap_enabled=review_overlap_enabled,
        review_overlap_max_in_flight=(
            effective_review_cap if review_enabled_value else review_cap),
        review_in_flight=review_batches,
        review_required=review_required,
        review_ready=review_ready,
        review_status=review_status,
        pending_approval=pending_value,
        work_order_status=work_status,
        must_review_count=must_value,
        blocking_count=blocking_value,
        delivery_ready=delivery_ready_value,
        delivery_blocked=delivery_blocked,
        failed=failed_value,
        failed_batches=failed_batches,
        error=error_text,
        overall_progress=overall_progress,
        overall_progress_completed=progress_completed,
        overall_progress_total=progress_total,
        locked_terms=locked_terms,
        pending_terms=pending_terms,
        term_conflicts=term_conflicts,
        zones=zones,
        seats=seats,
        markers=tuple(dict.fromkeys(markers)),
        notices=tuple(dict.fromkeys(notices)),
        active_roles=active_roles,
        role_events=normalized_events,
        missing_fields=tuple(dict.fromkeys(missing)),
    )


# Stable aliases for callers that use a shorter projection name.
build_snapshot = build_studio_snapshot
project_studio = build_studio_snapshot
project_studio_snapshot = build_studio_snapshot
studio_snapshot = build_studio_snapshot
project = build_studio_snapshot
