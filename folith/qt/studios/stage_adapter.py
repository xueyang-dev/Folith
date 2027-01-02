"""Thin UI adapter from the pure :class:`StudioSnapshot` to stage seats.

All concurrency, batch, review, planning and delivery state comes from
``folith.qt.studios.projection.build_studio_snapshot``.  This module only maps
that immutable snapshot onto the Qt-facing ``SeatState`` records and labels
used by the Living Editorial Studio stage.  It keeps zero engine logic here.
"""
from __future__ import annotations

import re
from dataclasses import replace

from .. import i18n, stage
from .projection import (
    ROLE_ARCHIVIST,
    ROLE_DELIVERER,
    ROLE_REVIEWER,
    ROLE_TERMINOLOGIST,
    ROLE_TRANSLATOR,
    STATE_NEEDS_CHIEF,
    STATE_WORKING,
    build_studio_snapshot,
)
from .scene import SeatState

_ACTIVE_RUNTIME_STATUSES = ("running", "waiting_external", "starting")
_PAUSED_RUNTIME_STATUSES = ("paused", "interrupted", "cancelled", "stalled", "pausing", "cancelling")
_EXTERNAL_PATH_RE = re.compile(r"(?:<external>[\\/]|~[\\/])[^\s\"'<>]+")


def _display_text(value) -> str:
    """Redact a user-facing reason and keep only the last path component."""
    from folith.engine.redaction import redact_error_text  # noqa: PLC0415

    text = redact_error_text(str(value or ""))

    def _filename(match):
        parts = [part for part in re.split(r"[\\/]+", match.group(0)) if part]
        return parts[-1] if parts else match.group(0)

    return _EXTERNAL_PATH_RE.sub(_filename, text)


def _operation_role(bench) -> str:
    operation = (getattr(bench, "_operations", {}) or {}).get(bench.job_id) or {}
    return str(operation.get("studio_role") or "")


def _role_connections(bench) -> tuple[str, str]:
    """Return (translator_connection, reviewer_connection) from real task records."""
    runtime = bench._last_runtime or {}
    active = runtime.get("active_connection") or {}
    t_label = str(active.get("label") or "").strip()
    r_label = str(active.get("reviewer_label") or "").strip()
    if not t_label or not r_label:
        state = bench._state or {}
        p_cfg = state.get("pipeline_config") or {}
        if isinstance(p_cfg, dict):
            translator = p_cfg.get("translator") or {}
            reviewer = p_cfg.get("reviewer") or {}
            if not t_label:
                provider = str((translator.get("provider") if isinstance(translator, dict) else "")
                               or state.get("provider") or "").strip()
                model = str((translator.get("model") if isinstance(translator, dict) else "")
                            or state.get("model") or "").strip()
                t_label = " · ".join(part for part in (provider, model) if part)
            if not r_label and isinstance(reviewer, dict):
                r_prov = str(reviewer.get("provider") or "").strip()
                r_mod = str(reviewer.get("model") or "").strip()
                if r_prov and r_mod:
                    r_label = f"{r_prov} · {r_mod}"
    return t_label, (r_label or t_label)


def _build_snapshot(bench, *, loading: bool, review: dict, blocking: int, must: int):
    state = bench._state or {}
    runtime = dict(bench._last_runtime or {})
    delivery = {} if loading else (getattr(bench, "_delivery_preview", {}) or {})
    role_events = ([] if loading else list(
        (getattr(bench, "_models", {}) or {}).get("role_events") or ()))
    operation_role = _operation_role(bench)
    if loading:
        review_map = {}
    else:
        review_map = review or {}
    if operation_role == "deliver":
        role_events.append({"role": ROLE_DELIVERER, "status": "running"})
    elif operation_role == "terms":
        runtime["stage"] = "terminology"
        runtime["stage_id"] = "terminology"
        if str(runtime.get("status") or "") not in (
                *_ACTIVE_RUNTIME_STATUSES, "pausing", "cancelling", "queued",
                "resume_requested", "retrying"):
            runtime["status"] = "running"
    elif operation_role == "review":
        role_events.append({"role": ROLE_REVIEWER, "status": "running"})
    elif operation_role == "translate":
        role_events.append({"role": ROLE_TRANSLATOR, "status": "running"})
    snap = build_studio_snapshot(
        state,
        runtime,
        review_map,
        delivery,
        role_events=role_events,
        must_review_count=None if loading else must,
        blocking_count=None if loading else blocking,
    )
    return snap


def _working_role(bench, snapshot) -> str:
    """Which role is currently executing, derived from the snapshot plus UI op."""
    operation_role = _operation_role(bench)
    if operation_role:
        return operation_role
    active_roles = set(snapshot.active_roles)
    if active_roles & {ROLE_TRANSLATOR, "translate"}:
        return "translate"
    if active_roles & {ROLE_REVIEWER, "repairer", "review"}:
        return "review"
    if active_roles & {ROLE_DELIVERER, "deliver"}:
        return "deliver"
    if ROLE_ARCHIVIST in active_roles or "details" in active_roles:
        return "details"
    if ROLE_TERMINOLOGIST in active_roles or "terms" in active_roles:
        return "terms"
    if (snapshot.status or "") not in _ACTIVE_RUNTIME_STATUSES:
        return ""
    stage_id = (snapshot.stage or "").strip()
    lowered = stage_id.lower()
    if lowered in ("terminology", "terms", "glossary"):
        return "terms"
    if lowered in ("delivery", "export"):
        return "deliver"
    if lowered in ("review", "segment_review"):
        return "review"
    if lowered in ("document_processing", "ocr", "segment_build",
                   "llm_cleanup", "understanding", "prepare", "preparation") \
            or not (bench._state or {}).get("p1_done"):
        return "details"
    if lowered in ("annotation", "academic_writing"):
        return ""
    # Fall back to the existing shared stage helper for legacy phase ids.
    try:
        headline = stage.stage_headline(
            runtime=bench._last_runtime or {}, state=bench._state or {})
        return str(headline.get("stage") or "")
    except Exception:  # noqa: BLE001 - projection must stay total
        return ""


def _hint_value(seat, fallback: str = "") -> str:
    if seat is None:
        return fallback
    text = str(seat.hint_text or "").strip()
    # The projection is Qt-free and speaks source strings; translate here.
    return i18n.tr(text) if text else fallback


def _needs_chief(seat) -> bool:
    return seat is not None and seat.state == STATE_NEEDS_CHIEF


def _working(seat) -> bool:
    return seat is not None and seat.state == STATE_WORKING


def _seat_hint(seat) -> tuple[str, str]:
    """Return (progress_text, pill) for a needs-chief snapshot seat."""
    if seat is None:
        return "", ""
    text = str(seat.hint_text or "").strip()
    if not text:
        return "", ""
    text = i18n.tr(text)
    count = seat.hint_count
    if seat.hint_kind in ("terms_conflict", "terms_pending") and count not in (None, 0):
        return text, f"{text} · {count}"
    return text, text


def _event_field(event, key: str, default=None):
    if isinstance(event, dict):
        return event.get(key, default)
    return getattr(event, key, default)


def _event_dict(event) -> dict:
    if event is None:
        return {}
    as_dict = getattr(event, "as_dict", None)
    if callable(as_dict):
        return as_dict()
    if isinstance(event, dict):
        return dict(event)
    return {}


def _event_scope(event) -> str:
    parts = []
    section_id = _event_field(event, "section_id")
    if section_id:
        parts.append(i18n.tr("章节 {c}", c=section_id))
    batch = _event_field(event, "batch")
    if batch is not None:
        parts.append(i18n.tr("批次 {b}", b=batch))
    return " · ".join(parts)


_EVENT_STATUS_LABELS = {
    "running": "运行中",
    "completed": "已完成",
    "failed": "失败",
    "paused": "已暂停",
    "cancelled": "已取消",
    "cancelling": "正在取消",
    "interrupted": "已中断",
    "stalled": "已停滞",
    "needs_review": "待审校",
    "rejected": "已拒绝",
    "skipped": "已跳过",
}


#: Internal operation ids from the role-event stream -> user-facing copy.
_EVENT_OPERATION_LABELS = {
    "translation": "翻译", "translation_generation": "翻译",
    "translation_batch": "翻译", "translation_retry": "翻译",
    "context_build": "翻译", "state_commit": "翻译",
    "state_commit_done": "翻译", "generation": "翻译",
    "generation_started": "翻译", "generation_done": "翻译",
    "repair": "修复", "repair_overlay": "修复",
    "translation_repair": "修复", "quality_repair": "修复",
    "shadow_repair": "修复",
    "review": "审校", "translation_review": "审校",
    "translation_semantic_review": "审校", "translation_qa": "审校",
    "translation_deterministic_qa": "审校", "final_review": "审校",
    "semantic_review": "审校", "semantic_review_done": "审校",
    "semantic_review_skipped": "审校",
    "semantic_review_skipped_low_risk": "审校",
    "deterministic_qa": "审校", "deterministic_qa_done": "审校",
    "suggested_shadow_review": "审校", "translation_review_complete": "审校",
    "delivery": "交付", "delivery_snapshot": "交付", "freeze": "交付",
}
_EVENT_ROLE_LABELS = {
    "translator": "译员", "reviewer": "审校", "repairer": "修复",
    "deliverer": "交付专员", "human": "人工",
}


def _event_basis_text(event) -> str:
    if event is None:
        return ""
    parts = []
    operation = _event_field(event, "operation")
    if operation:
        label = _EVENT_OPERATION_LABELS.get(str(operation).strip())
        if label:
            parts.append(i18n.tr(label))
    status = str(_event_field(event, "status") or "").strip().lower()
    if status:
        parts.append(i18n.tr(_EVENT_STATUS_LABELS.get(status, status)))
    scope = _event_scope(event)
    if scope:
        parts.append(scope)
    reason = _event_field(event, "reason")
    if reason:
        # Never surface a raw host path / account name from an error reason.
        parts.append(_display_text(reason))
    artifacts = _event_field(event, "artifacts") or ()
    if any(isinstance(artifact, dict) for artifact in artifacts):
        parts.append(i18n.tr("已记录产物"))
    handoff_from = _event_field(event, "handoff_from")
    handoff_to = _event_field(event, "handoff_to")
    source_label = _EVENT_ROLE_LABELS.get(str(handoff_from or "").strip(), "")
    target_label = _EVENT_ROLE_LABELS.get(str(handoff_to or "").strip(), "")
    if source_label and target_label:
        parts.append(i18n.tr("交接 {a} → {b}", a=i18n.tr(source_label),
                             b=i18n.tr(target_label)))
    elif source_label:
        parts.append(i18n.tr("交接 {a} → {b}", a=i18n.tr(source_label), b="—"))
    elif target_label:
        parts.append(i18n.tr("交接 {a} → {b}", a="—", b=i18n.tr(target_label)))
    return " · ".join(parts)


def _review_event_reason(bench, event, index):
    reason = _event_field(event, "reason")
    if reason:
        return str(reason)
    if isinstance(index, int):
        grouped = getattr(bench, "_review_items_by_segment", None) or {}
        for item in grouped.get(index) or ():
            if isinstance(item, dict) and item.get("reason"):
                return str(item["reason"])
        view = bench.review_panel.view() if not bench._projections_loading else {}
        for item in (view or {}).get("queue_items") or ():
            if (isinstance(item, dict) and item.get("segment_index") == index
                    and item.get("reason")):
                return str(item["reason"])
    return ""


def _with_role_event(state: SeatState, event, bench) -> SeatState:
    """Attach the latest real RoleEvent basis to one inspector seat."""
    if event is None:
        return state
    role = _event_field(event, "studio_role") or state.role
    scope = _event_scope(event)
    basis = _event_basis_text(event)
    event_dict = _event_dict(event)
    segment_ids = _event_field(event, "segment_ids") or ()
    segment_index = None
    if isinstance(segment_ids, (list, tuple)) and segment_ids:
        candidate = segment_ids[-1]
        if isinstance(candidate, int):
            segment_index = candidate
    row = (bench._rows_by_index.get(segment_index)
           if isinstance(segment_index, int) else None)
    reason = _review_event_reason(bench, event, segment_index)
    if reason:
        reason = _display_text(reason)
    updates = {
        "role_event": event_dict,
        "event_basis": basis,
    }
    if role in (ROLE_TRANSLATOR, "translate"):
        updates["source_heading"] = (
            f"{i18n.tr('最近落盘')} · {scope}" if scope else i18n.tr("最近落盘"))
        updates["target_heading"] = i18n.tr("已落盘译文")
        if row is not None:
            updates["sample_source"] = row.source or state.sample_source
            updates["sample_target"] = row.target or basis
        elif reason:
            updates["sample_target"] = reason
        else:
            updates["sample_target"] = basis or state.sample_target
    elif role in (ROLE_REVIEWER, "review"):
        updates["source_heading"] = (
            f"{i18n.tr('最近审校')} · {scope}" if scope else i18n.tr("最近审校"))
        updates["target_heading"] = i18n.tr("问题依据")
        if row is not None:
            updates["sample_source"] = row.source or state.sample_source
            updates["translation"] = row.target
        updates["sample_target"] = reason or basis or state.sample_target
    elif role in (ROLE_DELIVERER, "deliver"):
        updates["source_heading"] = (
            f"{i18n.tr('最近交付')} · {scope}" if scope else i18n.tr("最近交付"))
        updates["target_heading"] = i18n.tr("交付依据")
        updates["sample_target"] = reason or basis or state.sample_target
    else:
        if reason:
            updates["sample_target"] = reason
        elif scope or basis:
            updates["sample_target"] = basis or state.sample_target
    return replace(state, **updates)


def build_stage_projection(bench, chapters_model, view: dict, blocking: int) -> dict:
    """Build the Living Studio stage from the shared StudioSnapshot (read-only)."""
    loading = bench._projections_loading
    rows = bench._all_rows or []
    total_rows = len(rows)
    chapters = chapters_model.chapters
    review = {} if loading else bench.review_panel.view()
    must = int((review.get("group_counts") or {}).get("must") or 0)
    snapshot = _build_snapshot(bench, loading=loading, review=review,
                               blocking=int(blocking or 0) or None,
                               must=must or None)
    must = must or int(snapshot.must_review_count or 0)
    pending_label = bench.review_panel.pending_label(must) if must and not loading else ""
    blocking = blocking or int(snapshot.blocking_count or 0)
    trans_conn, review_conn = _role_connections(bench)
    role = _working_role(bench, snapshot)
    running = (snapshot.status or "") in _ACTIVE_RUNTIME_STATUSES
    paused = (snapshot.status or "") in _PAUSED_RUNTIME_STATUSES

    terms_view = {} if loading else (bench.terms_panel._view or {})
    term_rows = None if loading else terms_view.get("rows")
    term_count = len(term_rows) if term_rows is not None else None
    preview = {} if loading else (bench._delivery_preview or {})
    delivery_snapshot = preview.get("snapshot") or {}

    # Delivery state: ONLY snapshot.current proves a frozen delivered artifact exists!
    delivered = bool(delivery_snapshot.get("current"))
    deliver_blocked = bool(not loading and not delivered
                           and (blocking or snapshot.delivery_blocked))
    deliver_diverged = bool(delivery_snapshot.get("diverged") and not delivered)
    can_freeze = bool(preview.get("can_deliver") and not deliver_blocked and not delivered)

    # Capacity and observed concurrency are authoritative from StudioSnapshot.
    trans_count = max(1, int(snapshot.translator_seat_count or 1))
    capacity = snapshot.effective_concurrency or trans_count
    in_flight = list(snapshot.active_batches or ())
    readiness = review.get("readiness") or {}
    skipped = readiness.get("status") == "not_required"
    rev_count = max(0, int(snapshot.reviewer_seat_count or 0))
    if rev_count == 0 and not loading and (
            must or (bool(readiness) and not skipped)):
        # Pending manual review items (or an explicitly required review
        # readiness) still need a reviewer station even when independent
        # review is off.  Unknown readiness never invents headcount.
        cap = snapshot.review_overlap_max_in_flight or 1
        rev_count = max(1, min(4, int(cap)))
    # Separate true translation coverage (%) from 5-bucket chapter health bar!
    translated_rows = 0 if loading else len(chapters_model.translated)
    percent = round(100 * translated_rows / total_rows) if total_rows else 0
    all_translated = total_rows > 0 and translated_rows >= total_rows

    health = [0] * 5 if loading else list(chapters_model.totals)
    seats: list[SeatState] = []

    planning_seats = snapshot.planning_seats
    archivist = planning_seats[0] if len(planning_seats) > 0 else None
    terminologist = planning_seats[1] if len(planning_seats) > 1 else None

    # 1. Chief Archivist (建档助理) — minimal pill; full details in LiveInspector
    arch_working = role == "details"
    arch_needs_chief = _needs_chief(archivist)
    arch_done = bool((bench._state or {}).get("p1_done"))
    arch_progress, arch_pill = _seat_hint(archivist)
    if not arch_needs_chief:
        arch_pill = i18n.tr("建档")
    if loading:
        arch_progress, arch_pill = "—", i18n.tr("建档")
        arch_needs_chief = False
    arch_sample_target = (
        "—" if loading else
        arch_progress if arch_needs_chief and arch_progress else
        i18n.tr("大纲、任务摘要与译前配置已就绪，点击可查看完整任务详情。")
    )
    seats.append(SeatState(
        seat_id="details",
        role="details",
        title=i18n.tr("建档助理"),
        pill=arch_pill,
        activity="needs_chief" if arch_needs_chief else ("working" if arch_working else "idle"),
        tone=("error" if arch_needs_chief and (archivist and archivist.tone == "danger")
              else "attention" if arch_needs_chief else
              "active" if arch_working else ("done" if arch_done else "idle")),
        badge="!",
        badge_tone="danger",
        scope=i18n.tr("全书 {n} 段 · {c} 个章节范围", n=total_rows, c=max(1, len(chapters))),
        connection=trans_conn,
        progress_text=(arch_progress if arch_needs_chief else
                       i18n.tr("建档中") if arch_working else
                       i18n.tr("已建档") if arch_done else i18n.tr("待开始")),
        source_heading=i18n.tr("当前文档"),
        target_heading=i18n.tr("建档状态"),
        sample_source="—" if loading else bench.title_label.text(),
        sample_target=arch_sample_target,
        primary_cta=i18n.tr("查看任务详情"),
        target_page="details",
        phase_offset=0.0,
    ))
    if not arch_needs_chief:
        seats[-1].badge = ""
    seats[-1] = _with_role_event(
        seats[-1], None if loading else getattr(archivist, "role_event", None), bench)

    # 2. Terminologist (术语专员) — clear stale previous-job terms while loading.
    terms_working = role == "terms"
    terms_pending = 0 if loading else int(terms_view.get("pending_count") or 0)
    terms_blocked = False if loading else bool(bench._terms_blocked)
    terms_needs_chief = False if loading else (_needs_chief(terminologist) or terms_blocked)
    terms_progress, terms_hint_pill = _seat_hint(terminologist)
    if loading:
        terms_working = False
        terms_pill = i18n.tr("术语")
    elif terms_needs_chief:
        if terms_progress:
            terms_pill = terms_hint_pill or terms_progress
        else:
            terms_pill = i18n.tr("术语 · {v0} 待确认", v0=terms_pending)
    else:
        terms_pill = i18n.tr("术语")
    first_term = term_rows[0] if (not loading and term_rows) else {}
    term_src = str(first_term.get("source") or "").strip() if isinstance(first_term, dict) else ""
    term_pref = (
        str(first_term.get("preferred") or first_term.get("target") or "").strip()
        if isinstance(first_term, dict) else ""
    )
    locked_terms = getattr(terminologist, "locked_term_count", None)
    shown_terms = locked_terms if locked_terms is not None else term_count
    term_scope = "—" if loading else i18n.tr(
        "已收录术语 {n} 条", n=shown_terms if shown_terms is not None else "—")
    terms_badge = ""
    terms_badge_tone = "attention"
    if not loading and shown_terms:
        terms_badge = f"✓ {shown_terms}"
        terms_badge_tone = "done"
    if terms_needs_chief:
        terms_badge = "!"
        terms_badge_tone = "danger" if (terminologist and terminologist.tone == "danger") else "attention"
    seats.append(SeatState(
        seat_id="terms",
        role="terms",
        title=i18n.tr("术语专员"),
        pill=terms_pill,
        activity=("needs_chief" if terms_needs_chief else
                  "working" if terms_working else "idle"),
        tone=("active" if terms_working else "error" if terms_needs_chief and
              (terminologist and terminologist.tone == "danger") else
              "attention" if terms_needs_chief else
              "done" if term_count else "idle"),
        badge=terms_badge,
        badge_tone=terms_badge_tone,
        scope=term_scope,
        connection=trans_conn,
        progress_text=("—" if loading else
                       terms_progress if terms_needs_chief else
                       i18n.tr("工作中") if terms_working else
                       i18n.tr("待确认") if terms_needs_chief else i18n.tr("已同步")),
        source_heading=i18n.tr("代表术语") if term_src else i18n.tr("术语状态"),
        target_heading=i18n.tr("首选译名") if term_pref else i18n.tr("同步说明"),
        sample_source="—" if loading else (term_src or i18n.tr("项目术语表与专名约束")),
        sample_target="—" if loading else (
            term_pref or i18n.tr("已锁定的核心译名会自动注入各并行译员批次。")
        ),
        primary_cta=i18n.tr("确认术语") if terms_needs_chief else i18n.tr("管理术语"),
        target_page="terms",
        phase_offset=0.2,
    ))
    seats[-1] = _with_role_event(
        seats[-1], None if loading else getattr(terminologist, "role_event", None), bench)

    # 3. Dynamic parallel translator seats — 1..6 mapped 1:1 to StudioSnapshot.
    def _latest_row_for(segment_range):
        if not segment_range:
            return None
        start, end = segment_range
        latest = None
        for index in range(start, end + 1):
            row = bench._rows_by_index.get(index)
            if row is not None and str(getattr(row, "target", "") or "").strip():
                latest = row
        return latest

    translator_snaps = snapshot.translator_seats
    for i in range(trans_count):
        snap_seat = translator_snaps[i] if i < len(translator_snaps) else None
        name = i18n.tr("译员 {n}", n=i + 1) if trans_count > 1 else i18n.tr("译员")
        batch_no = (snap_seat.batches[0] if snap_seat and snap_seat.batches else
                    in_flight[i] if i < len(in_flight) else None)
        event = None if loading else getattr(snap_seat, "role_event", None)
        event_active = bool(event is not None and event.status == "running")
        failed = _needs_chief(snap_seat)
        latest = None
        start = (snap_seat.segment_range[0] + 1) if snap_seat and snap_seat.segment_range else None
        end = (snap_seat.segment_range[1] + 1) if snap_seat and snap_seat.segment_range else None
        seg_detail = (i18n.tr("负责第 {a}–{b} 段", a=start, b=end)
                      if start is not None and end is not None else "")
        chapter_range = str(getattr(snap_seat, "chapter_range", "") or "") if snap_seat else ""
        chapter_bit = f" · {chapter_range}" if chapter_range else ""
        # 全局进度集中在顶部概览条；译员工位详情只呈现本席位的模型、当前批次、负责段落和状态。
        source_heading = i18n.tr("当前批次")
        target_heading = i18n.tr("工位说明")
        if loading:
            active = False
            failed = False
            progress_text = "—"
            scope = "—"
            sample_source = "—"
            sample_target = "—"
            pill = name
            tone = "idle"
        elif failed:
            active = False
            hint_text = _hint_value(snap_seat, i18n.tr("失败"))
            progress_text = hint_text
            scope = " · ".join(filter(None, (
                i18n.tr("批次 {b}", b=batch_no) if batch_no is not None else "",
                seg_detail,
            ))) or hint_text
            source_heading = i18n.tr("负责段落") if seg_detail else i18n.tr("当前批次")
            sample_source = seg_detail or (i18n.tr("批次 {b}", b=batch_no) if batch_no is not None else "—")
            sample_target = i18n.tr("该工位出现运行错误，请打开工作台查看并重试。")
            pill = f"{name} · {progress_text}"
            tone = "error" if (snap_seat and snap_seat.tone == "danger") else "attention"
        elif paused and not event_active:
            active = False
            progress_text = i18n.tr("已暂停")
            scope = i18n.tr("当前未分配在途批次")
            source_heading = i18n.tr("当前批次")
            target_heading = i18n.tr("负责段落")
            sample_source = "—"
            sample_target = "—"
            pill = f"{name} · {progress_text}"
            tone = "idle"
        elif batch_no is not None and (running or event_active):
            active = bool(_working(snap_seat) and (running or event_active)) or (
                snap_seat is None and batch_no is not None and running)
            progress_text = i18n.tr("处理批次 #{b}", b=batch_no)
            latest = _latest_row_for(getattr(snap_seat, "segment_range", None))
            batch_label = i18n.tr("批次 {b}", b=batch_no)
            scope = " · ".join(filter(None, (batch_label, seg_detail))) + chapter_bit
            if latest is not None:
                source_heading = i18n.tr("原文")
                target_heading = i18n.tr("译文")
                sample_source = latest.source
                sample_target = latest.target
            else:
                source_heading = i18n.tr("当前批次")
                target_heading = i18n.tr("负责段落")
                sample_source = " · ".join(filter(None, (batch_label, chapter_range)))
                sample_target = seg_detail or i18n.tr("翻译中")
            pill = f"{name} · {batch_label}"
            tone = "active" if active else ("done" if all_translated else "idle")
        elif (role == "translate" and (running or event_active)) and not in_flight and i == 0:
            active = True
            progress_text = i18n.tr("翻译中")
            scope = i18n.tr("翻译中")
            source_heading = i18n.tr("当前批次")
            target_heading = i18n.tr("负责段落")
            sample_source = i18n.tr("翻译中")
            sample_target = "—"
            pill = name
            tone = "active"
        else:
            active = False
            progress_text = i18n.tr("已完成") if all_translated else i18n.tr("待机")
            scope = i18n.tr("已完成") if all_translated else i18n.tr("当前未分配在途批次")
            source_heading = i18n.tr("当前批次")
            target_heading = i18n.tr("当前状态") if all_translated else i18n.tr("负责段落")
            sample_source = i18n.tr("已完成") if all_translated else "—"
            sample_target = (
                i18n.tr("全书译文已全部就绪，可进入工作台审阅或精修。")
                if all_translated
                else "—"
            )
            pill = f"{name} · {progress_text}"
            tone = "done" if all_translated else "idle"
        seats.append(SeatState(
            seat_id=f"translate-{i}",
            role="translate",
            title=name,
            pill=pill,
            activity="needs_chief" if failed else ("working" if active else "idle"),
            tone=tone,
            badge="!" if failed else "",
            badge_tone="danger",
            scope=scope,
            connection=trans_conn,
            progress_text=progress_text,
            source_heading=source_heading,
            target_heading=target_heading,
            sample_source=sample_source,
            sample_target=sample_target,
            primary_cta=i18n.tr("查看实时译文") if active else i18n.tr("查看译文"),
            segment_index=None,
            target_page="translate",
            phase_offset=(.1 + i * 0.25) % 1.0,
        ))
        # 等待、暂停、已完成态不沿用过时的历史角色事件段落。
        if active or failed:
            seats[-1] = _with_role_event(seats[-1], event, bench)


    # 4. Dynamic parallel reviewer seats — 0..4 mapped from StudioSnapshot.
    unhandled = [] if loading else chapters_model.pending_review
    review_running = role == "review"
    review_step = next((step for step in view.get("steps", ()) if step["id"] == "review"), {})
    review_done = review_step.get("state") == stage.DONE
    reviewer_snaps = snapshot.reviewer_seats
    for i in range(rev_count):
        snap_seat = reviewer_snaps[i] if i < len(reviewer_snaps) else None
        name = i18n.tr("审校 {n}", n=i + 1) if rev_count > 1 else i18n.tr("审校")
        assigned = unhandled[i] if i < len(unhandled) else None
        is_primary_alert = (i == 0 and must > 0)
        snap_alert = _needs_chief(snap_seat)
        hint_text = _hint_value(snap_seat)
        event = None if loading else getattr(snap_seat, "role_event", None)
        event_active = bool(event is not None and event.status == "running")
        rev_needs_chief = bool(snap_alert or assigned or is_primary_alert)
        rev_working = (
            not rev_needs_chief
            and ((_working(snap_seat) and (running or event_active))
                 or (review_running and not assigned and i == 0))
        )
        seg_idx = assigned.get("segment_index") if isinstance(assigned, dict) else None
        row = bench._rows_by_index.get(seg_idx) if isinstance(seg_idx, int) else None
        reason = i18n.tr_dynamic(str(assigned.get("reason") or "")) if isinstance(assigned, dict) else ""
        if is_primary_alert:
            pill = f"{name} · {pending_label}"
        elif rev_needs_chief and hint_text:
            pill = f"{name} · {hint_text}"
        else:
            pill = name
        if loading:
            rev_needs_chief = rev_working = False
            pill = name
            progress_text = "—"
            scope = "—"
            sample_source = sample_target = translation_text = "—"
            review_id = ""
            segment_index = None
            primary_cta = i18n.tr("进入审校")
            tone = "idle"
        else:
            if rev_needs_chief:
                progress_text = hint_text or (
                    pending_label if is_primary_alert else
                    i18n.tr("待处理") if assigned else i18n.tr("待核")
                )
            elif paused and not rev_working:
                progress_text = i18n.tr("已暂停")
            else:
                progress_text = (i18n.tr("审校中") if rev_working else
                                 i18n.tr("已完成") if review_done else i18n.tr("待机"))
            rev_batch = snap_seat.batches[0] if (snap_seat and snap_seat.batches) else None
            rev_batch_text = i18n.tr("批次 {b}", b=rev_batch) if rev_batch is not None else ""
            if isinstance(seg_idx, int):
                segment = i18n.tr("第 {v0} 段", v0=seg_idx + 1)
                scope = " · ".join(filter(None, (segment, rev_batch_text)))
                pill = f"{name} · {segment}"
            elif rev_batch_text:
                scope = rev_batch_text
            elif paused and not rev_working:
                scope = i18n.tr("已暂停")
            else:
                scope = i18n.tr("独立审校复核")
            sample_source = row.source if row else "—"
            translation_text = row.target if row and reason else ""
            sample_target = (
                reason if reason else
                row.target if row else
                i18n.tr("已暂停") if (paused and not rev_working) else
                i18n.tr("当前无必须处理的审校问题。")
            )
            review_id = str(assigned.get("id") or "") if assigned and row else ""
            segment_index = seg_idx if isinstance(seg_idx, int) else None
            primary_cta = (
                i18n.tr("处理第 {n} 段", n=seg_idx + 1) if isinstance(seg_idx, int)
                else i18n.tr("进入审校")
            )
            tone = ("attention" if rev_needs_chief else
                    "active" if rev_working else ("done" if review_done else "idle"))
        seats.append(SeatState(
            seat_id=f"review-{i}",
            role="review",
            title=name,
            pill=pill,
            activity="needs_chief" if rev_needs_chief else ("working" if rev_working else "idle"),
            tone=tone,
            badge="!" if rev_needs_chief and (not assigned or assigned.get("kind") != "missing") else "",
            badge_tone="danger" if rev_needs_chief and (snap_seat and snap_seat.tone == "danger") else "attention",
            scope=scope,
            connection=review_conn,
            progress_text=progress_text,
            source_heading=i18n.tr("待核原文") if row else i18n.tr("负责段落"),
            target_heading=(i18n.tr("审校说明") if reason else
                            i18n.tr("当前译文") if row else i18n.tr("当前状态")),
            sample_source=sample_source,
            translation=translation_text,
            sample_target=sample_target,
            review_id=review_id,
            primary_cta=primary_cta,
            segment_index=segment_index,
            target_page="review",
            phase_offset=0.15 + i * 0.35,
        ))
        if rev_working or rev_needs_chief:
            seats[-1] = _with_role_event(seats[-1], event, bench)

    # 5. Delivery Specialist (交付专员 -> walks to Chief's Desk ONLY when frozen snapshot exists)
    delivery_snaps = snapshot.delivery_seats
    deliver_seat = delivery_snaps[0] if delivery_snaps else None
    deliver_event = None if loading else getattr(deliver_seat, "role_event", None)
    deliver_event_active = bool(
        deliver_event is not None and deliver_event.status == "running")
    packing = (not loading) and (not delivered) and (
        role == "deliver"
        or (_working(deliver_seat) and (running or deliver_event_active)))
    deliver_needs_chief = (not loading) and (
        deliver_blocked or _needs_chief(deliver_seat)) and not delivered
    deliver_hint = _hint_value(deliver_seat)
    review_failed = int((review.get("progress") or {}).get("failed") or 0)
    if deliver_blocked and blocking:
        deliver_block_reason = i18n.tr("{count} 项阻断", count=blocking)
        deliver_pill = i18n.tr("交付 · {count} 项阻断", count=blocking)
    elif deliver_blocked and review_failed:
        deliver_block_reason = i18n.tr("{v0} 段未完成", v0=review_failed)
        deliver_pill = i18n.tr("交付 · {v0}", v0=deliver_block_reason)
    elif deliver_blocked and must:
        deliver_block_reason = pending_label
        deliver_pill = i18n.tr("交付 · {v0}", v0=deliver_block_reason)
    else:
        deliver_block_reason = ""
        deliver_pill = (
            i18n.tr("交付 · 已送达") if delivered
            else i18n.tr("交付 · 当前稿已变更") if deliver_diverged
            else i18n.tr("交付 · 可生成") if can_freeze
            else i18n.tr("交付 · {v0}", v0=deliver_hint) if deliver_needs_chief and deliver_hint
            else i18n.tr("交付")
        )
    deliver_tone = (
        "active" if packing else "error" if deliver_blocked
        else "done" if delivered
        else "attention" if deliver_diverged or deliver_needs_chief
        else "active" if can_freeze
        else "idle"
    )
    deliver_progress_text = (
        i18n.tr("工作中") if packing else
        (deliver_block_reason or i18n.tr("有阻断项")) if deliver_blocked
        else i18n.tr("已递交至总编桌") if delivered
        else i18n.tr("当前稿已变更") if deliver_diverged
        else deliver_hint if deliver_needs_chief and deliver_hint
        else i18n.tr("待生成交付") if can_freeze
        else i18n.tr("待命")
    )
    deliver_sample = (
        "—" if loading else
        i18n.tr("成品稿件已递交至前景总编席，点击桌上的稿件即可翻开完整工作台。") if delivered
        else i18n.tr("预检已通过，还没有生成交付；请前往交付页生成。") if can_freeze
        else i18n.tr("译审与预检完成后，生成交付即可由交付专员将成稿递送到总编桌。")
    )
    deliver_cta = (
        i18n.tr("查看交付文件") if delivered
        else i18n.tr("前往生成交付") if can_freeze
        else i18n.tr("查看交付")
    )
    if loading:
        deliver_pill = i18n.tr("交付")
        deliver_tone = "idle"
        deliver_progress_text = "—"
        deliver_cta = i18n.tr("查看交付")
    seats.append(SeatState(
        seat_id="deliver",
        role="deliver",
        title=i18n.tr("交付专员"),
        pill=deliver_pill,
        activity=("needs_chief" if deliver_needs_chief else
                  "working" if packing else "idle"),
        tone=deliver_tone,
        badge="!" if deliver_blocked or deliver_needs_chief else ("✓" if delivered else ""),
        badge_tone="error" if deliver_blocked or deliver_needs_chief else "done",
        scope=("—" if loading else i18n.tr("交付预检、成品封装与工作报告")),
        connection=i18n.tr("本地格式导出引擎"),
        progress_text=deliver_progress_text,
        source_heading=i18n.tr("交付文档"),
        target_heading=i18n.tr("交付状态"),
        sample_source="—" if loading else bench.title_label.text(),
        sample_target=deliver_sample,
        primary_cta=deliver_cta,
        target_page="deliver",
        phase_offset=0.74,
    ))
    seats[-1] = _with_role_event(seats[-1], deliver_event, bench)

    # The overview reflects configured capacity and observed batches separately.
    zone_labels = {
        "translate": (
            i18n.tr("翻译工区 · {k}/{n} 路在途",
                    k=len(in_flight), n=capacity)
            if in_flight and capacity > 1
            else (i18n.tr("翻译工区 · {n} 路并行", n=capacity)
                  if capacity > 1 else i18n.tr("翻译工区"))
        ),
        "review": (
            i18n.tr("审校工区 · {n} 路并行", n=rev_count)
            if rev_count > 1 else i18n.tr("审校工区")
        ),
    }

    chief = snapshot.chief_seat
    chief_hint = _hint_value(chief)
    if not loading and not delivered and not can_freeze and snapshot.pending_approval:
        tray_sub = chief_hint or i18n.tr("待审批")
    elif not loading and not delivered and not can_freeze and (
            snapshot.failed or (snapshot.blocking_count or 0) > 0
            or (snapshot.must_review_count or 0) > 0):
        tray_sub = chief_hint or (
            i18n.tr("失败") if snapshot.failed else
            i18n.tr("必须处理 {v0}", v0=snapshot.blocking_count)
            if (snapshot.blocking_count or 0) > 0 else
            pending_label
        )
    elif loading:
        tray_sub = "—"
    else:
        tray_sub = deliver_cta if delivered or can_freeze else i18n.tr("打开完整工作台")
    tray_target_page = "deliver" if (delivered or can_freeze) else "translate"

    if must:
        review_status, review_tone = pending_label, "attention"
    elif skipped or snapshot.review_enabled is False:
        review_status, review_tone = i18n.tr("未启用"), "idle"
    elif review_done:
        review_status, review_tone = i18n.tr("已完成"), "done"
    elif review_running:
        review_status, review_tone = i18n.tr("审校中"), "active"
    else:
        review_status = review_step.get("hint") or i18n.tr("待机")
        review_tone = "attention" if review_step.get("state") == stage.ATTENTION else "idle"
    delivery_status = (
        i18n.tr("{count} 项阻断", count=blocking) if deliver_blocked and blocking
        else deliver_block_reason if deliver_blocked and deliver_block_reason
        else deliver_progress_text
    )
    overflow = i18n.tr("折叠 {n} 席", n=snapshot.overflow_seats) if snapshot.overflow_seats else ""
    translation_heading = " · ".join(filter(None, (zone_labels["translate"], overflow)))
    overview = {
        "translate": (translation_heading, "—" if loading else
                      i18n.tr("{v0}/{v1} 段", v0=translated_rows, v1=total_rows),
                      "done" if all_translated else "active", None if loading else percent),
        "review": (zone_labels["review"], "—" if loading else review_status, review_tone, None,
                   i18n.tr("审校工区（{n} 路并行审校）", n=rev_count) if rev_count > 1 else ""),
        "deliver": (i18n.tr("交付"), "—" if loading else delivery_status, deliver_tone),
    }
    review_disabled_note = ""
    if skipped and must == 0:
        review_disabled_note = i18n.tr("当前任务未启用独立审校")
    return {
        "overview": overview,
        "seats": seats,
        "trans_count": trans_count,
        "rev_count": rev_count,
        "review_disabled_note": review_disabled_note,
        "book_title": bench.title_label.text() or "—",
        "tray_subtitle": tray_sub,
        "tray_target_page": tray_target_page,
        "delivered": delivered,
        "health_counts": health,
        "percent": percent,
        "zone_labels": zone_labels,
        "overflow_badge": overflow,
        "overflow_seats": snapshot.overflow_seats,
        "loading": loading,
    }
