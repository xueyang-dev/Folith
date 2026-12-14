"""Pure read-only projection from WorkbenchView state to Living Studio panoramic seats."""
from __future__ import annotations

from .. import i18n
from .scene import SeatState


def _batch_concurrency(bench) -> tuple[int, list[int]]:
    """Derive real translation seat count (1..4) and active in-flight batch indices."""
    state = bench._state or {}
    plan = state.get("batch_plan") or {}
    runtime = bench._last_runtime or {}
    in_flight = [int(x) for x in (runtime.get("in_flight") or ()) if isinstance(x, (int, float))]
    cfg_conc = plan.get("concurrency")
    if cfg_conc is None:
        cfg_conc = (state.get("pipeline_config") or {}).get("translation_concurrency")
    try:
        conc = int(cfg_conc) if cfg_conc is not None else 1
    except (TypeError, ValueError):
        conc = 1
    count = max(1, min(4, max(conc, len(in_flight))))
    return count, in_flight


def _review_concurrency(bench, skipped: bool) -> int:
    """Derive real review seat count (0..2); returns 0 when review is disabled."""
    if skipped:
        return 0
    state = bench._state or {}
    plan = state.get("batch_plan") or {}
    cap = plan.get("review_overlap_in_flight_cap")
    if cap is None:
        cap = (state.get("pipeline_config") or {}).get("max_review_in_flight")
    try:
        count = int(cap) if cap is not None else 1
    except (TypeError, ValueError):
        count = 1
    return max(1, min(2, count))


def _connection_label(bench) -> str:
    cfg = bench.config
    if cfg is None:
        return ""
    model = str(getattr(cfg, "model", "") or "").strip()
    provider = str(getattr(cfg, "provider", "") or "").strip()
    if provider and model:
        return f"{provider} · {model}"
    return model or provider


def _slice_bounds(total: int, slots: int, slot_index: int) -> tuple[int, int]:
    if total <= 0:
        return 0, -1
    start = (total * slot_index) // slots
    end = (total * (slot_index + 1)) // slots - 1
    return start, max(start, min(total - 1, end))


def _slice_label(chapters, start: int, end: int) -> str:
    if end < start:
        return "—"
    matched = [c.title for c in chapters if c.last >= start and c.first <= end]
    if len(matched) == 1:
        return matched[0]
    if len(matched) > 1:
        return f"{matched[0]}–{matched[-1]}"
    return i18n.tr("第 {a}–{b} 段", a=start + 1, b=end + 1)


def build_stage_projection(bench, chapters_model, view: dict, blocking: int) -> dict:
    """Build the complete Living Studio panoramic stage projection without side effects."""
    loading = bench._projections_loading
    started = bench.task_started()
    rows = bench._all_rows or []
    total_rows = len(rows)
    chapters = chapters_model.chapters
    runtime = bench._last_runtime or {}
    status = str(runtime.get("status") or "")
    running = status in ("running", "waiting_external", "starting")
    conn = _connection_label(bench)

    review = bench.review_panel.view() if not loading else {}
    must = int((review.get("group_counts") or {}).get("must") or 0)
    skipped = (review.get("readiness") or {}).get("status") == "not_required"
    terms_view = bench.terms_panel._view or {}
    term_rows = terms_view.get("rows")
    term_count = len(term_rows) if term_rows is not None else None
    preview = bench._delivery_preview or {}
    snapshot = preview.get("snapshot") or {}
    can_deliver = bool(preview.get("can_deliver") or snapshot.get("current"))

    trans_count, in_flight = _batch_concurrency(bench)
    rev_count = _review_concurrency(bench, skipped and must == 0)

    # Aggregate 5-bucket book health counts across all chapters
    health = [0, 0, 0, 0, 0]
    for ch in chapters:
        for i in range(5):
            health[i] += ch.counts[i]
    if sum(health) == 0 and total_rows > 0:
        translated = sum(1 for r in rows if r.target.strip())
        health = [translated, 0, 0, 0, max(0, total_rows - translated)]
    translated_total = sum(health[:4])
    percent = round(100 * translated_total / total_rows) if total_rows else 0

    seats: list[SeatState] = []

    # 1. Chief Archivist (建档助理)
    arch_working = running and not bench._state.get("p1_done")
    arch_done = bool(bench._state.get("p1_done"))
    seats.append(SeatState(
        seat_id="details",
        role="details",
        title=i18n.tr("建档助理"),
        pill=i18n.tr("主编 · 已建档") if arch_done else i18n.tr("主编 · 准备"),
        activity="working" if arch_working else "idle",
        tone="active" if arch_working else ("done" if arch_done else "idle"),
        badge="✓" if arch_done and not loading else "",
        badge_tone="done",
        scope=i18n.tr("全书 {n} 段 · {c} 个章节范围", n=total_rows, c=max(1, len(chapters))),
        connection=conn,
        progress_text=i18n.tr("建档中") if arch_working else (i18n.tr("已建档") if arch_done else i18n.tr("待开始")),
        sample_source=bench.title_label.text(),
        sample_target=i18n.tr("大纲、任务摘要与译前配置已就绪，点击可查看完整任务详情。"),
        target_page="details",
        phase_offset=0.0,
    ))

    # 2. Terminologist (术语专员)
    terms_pending = int(terms_view.get("pending_count") or 0)
    terms_blocked = bool(bench._terms_blocked)
    terms_badge = (
        i18n.tr("待确认 {v0}", v0=terms_pending) if terms_blocked
        else (f"✓ {term_count}" if term_count else "")
    )
    first_term = term_rows[0] if term_rows else {}
    seats.append(SeatState(
        seat_id="terms",
        role="terms",
        title=i18n.tr("术语专员"),
        pill=i18n.tr("术语 · {status}", status=str(term_count) if term_count is not None else "—"),
        activity="needs_chief" if terms_blocked else "idle",
        tone="attention" if terms_blocked else ("done" if term_count else "idle"),
        badge=terms_badge,
        badge_tone="attention" if terms_blocked else "done",
        scope=i18n.tr("已收录术语 {n} 条", n=term_count if term_count is not None else "—"),
        connection=conn,
        progress_text=i18n.tr("待确认") if terms_blocked else i18n.tr("已同步"),
        sample_source=str(first_term.get("source") or i18n.tr("项目术语表与专名约束")),
        sample_target=str(first_term.get("target") or i18n.tr("已锁定的核心译名会自动注入各并行译员批次。")),
        target_page="terms",
        phase_offset=0.2,
    ))

    # 3. Dynamic 1..4 Parallel Translator Seats (译员并行工区)
    for i in range(trans_count):
        start, end = _slice_bounds(total_rows, trans_count, i)
        slice_rows = rows[start:end + 1] if end >= start else []
        done_in_slice = sum(1 for r in slice_rows if r.target.strip())
        slice_total = len(slice_rows)
        slice_pct = round(100 * done_in_slice / slice_total) if slice_total else 0
        slice_all_done = slice_total > 0 and done_in_slice >= slice_total

        if running and started and not slice_all_done:
            if in_flight:
                active = i < len(in_flight) or not slice_all_done
            else:
                active = True
        else:
            active = False

        # Pick the most recent translated row (or first pending row) inside this worker's slice
        focus_row = None
        for r in reversed(slice_rows):
            if r.target.strip():
                focus_row = r
                break
        if focus_row is None and slice_rows:
            focus_row = slice_rows[0]

        name = i18n.tr("译员 {n}", n=i + 1) if trans_count > 1 else i18n.tr("译员")
        short_scope = _slice_label(chapters, start, end)
        pill = f"{name} · {slice_pct}%" if slice_total else f"{name} · —"
        seats.append(SeatState(
            seat_id=f"translate-{i}",
            role="translate",
            title=name,
            pill=pill,
            activity="working" if active else "idle",
            tone="active" if active else ("done" if slice_all_done else "idle"),
            badge=f"{slice_pct}%" if active else "",
            badge_tone="active",
            scope=f"{short_scope} · {done_in_slice}/{slice_total}",
            connection=conn,
            progress_text=i18n.tr("翻译中 {n}%", n=slice_pct) if active else (
                i18n.tr("已完成") if slice_all_done else i18n.tr("待机")
            ),
            sample_source=focus_row.source_preview if focus_row else "—",
            sample_target=(focus_row.target_preview or i18n.tr("（待翻译）")) if focus_row else "—",
            segment_index=focus_row.index if focus_row else None,
            target_page="translate",
            phase_offset=(i * 0.25) % 1.0,
        ))

    # 4. Dynamic 0..2 Parallel Reviewer Seats (审校并行工区)
    unhandled = [item for item in (bench._review_items or ())
                 if item.get("list_group") == "must" and not item.get("handled")]
    for i in range(rev_count):
        name = i18n.tr("审校 {n}", n=i + 1) if rev_count > 1 else i18n.tr("审校")
        assigned = unhandled[i] if i < len(unhandled) else None
        is_primary_alert = (i == 0 and must > 0)
        rev_working = running and bool(bench._state.get("p2_done")) and not is_primary_alert
        seg_idx = assigned.get("segment_index") if isinstance(assigned, dict) else None
        row = bench._rows_by_index.get(seg_idx) if isinstance(seg_idx, int) else None
        reason = str(assigned.get("reason") or "") if isinstance(assigned, dict) else ""

        seats.append(SeatState(
            seat_id=f"review-{i}",
            role="review",
            title=name,
            pill=i18n.tr("{name} · {count} 待核", name=name, count=must) if is_primary_alert else name,
            activity="needs_chief" if is_primary_alert else ("working" if rev_working else "idle"),
            tone="attention" if is_primary_alert else ("active" if rev_working else ("done" if started and must == 0 else "idle")),
            badge=i18n.tr("{count} 待核", count=must) if is_primary_alert else "",
            badge_tone="attention",
            scope=i18n.tr("共享审校队列 · 必须处理 {v0}", v0=must) if is_primary_alert else i18n.tr("独立审校复核"),
            connection=conn,
            progress_text=i18n.tr("{count} 待核", count=must) if is_primary_alert else (
                i18n.tr("审校中") if rev_working else i18n.tr("待机")
            ),
            sample_source=row.source_preview if row else i18n.tr("共享审校队列"),
            sample_target=reason or (row.target_preview if row else i18n.tr("当前无必须处理的审校问题。")),
            segment_index=seg_idx if isinstance(seg_idx, int) else None,
            target_page="review",
            phase_offset=0.15 + i * 0.35,
        ))

    # 5. Delivery Specialist (交付专员 -> walks to Chief's Desk when delivered!)
    deliver_blocked = bool(blocking and not snapshot.get("current"))
    deliver_diverged = bool(snapshot.get("diverged"))
    deliver_ready = bool(can_deliver and not deliver_blocked)
    deliver_pill = (
        i18n.tr("交付 · {count} 项阻断", count=blocking) if deliver_blocked
        else i18n.tr("交付 · 已送达") if deliver_ready
        else i18n.tr("交付 · 当前稿已变更") if deliver_diverged
        else i18n.tr("交付 · 待预检")
    )
    seats.append(SeatState(
        seat_id="deliver",
        role="deliver",
        title=i18n.tr("交付专员"),
        pill=deliver_pill,
        activity="needs_chief" if deliver_blocked else "idle",
        tone="error" if deliver_blocked else ("done" if deliver_ready else ("attention" if deliver_diverged else "idle")),
        badge=i18n.tr("{count} 项阻断", count=blocking) if deliver_blocked else ("✓" if deliver_ready else ""),
        badge_tone="error" if deliver_blocked else "done",
        scope=i18n.tr("交付预检、成品封装与工作报告"),
        connection=i18n.tr("本地格式导出引擎"),
        progress_text=i18n.tr("有阻断项") if deliver_blocked else (
            i18n.tr("已递交至总编桌") if deliver_ready else i18n.tr("待命")
        ),
        sample_source=bench.title_label.text(),
        sample_target=(
            i18n.tr("成品稿件已递交至前景总编席，点击桌上的稿件即可翻开完整工作台。")
            if deliver_ready
            else i18n.tr("译审与预检完成后，交付专员会将成稿亲自递送到总编桌。")
        ),
        target_page="deliver",
        phase_offset=0.5,
    ))

    # Zone headers reflecting live concurrency
    zone_labels = {
        "plan": i18n.tr("建档 · 术语"),
        "translate": i18n.tr("翻译工区 · {n} 路并行", n=trans_count) if trans_count > 1 else i18n.tr("翻译工区"),
        "review": (
            i18n.tr("审校工区 · {n} 路并行", n=rev_count) if rev_count > 1
            else i18n.tr("审校工区")
        ),
        "deliver": i18n.tr("交付台 → 总编桌") if deliver_ready else i18n.tr("交付装帧台"),
    }

    tray_sub = (
        i18n.tr("已递交成稿 · 点此翻开工作台") if deliver_ready
        else i18n.tr("点此翻开工作台精修")
    )

    return {
        "seats": seats,
        "trans_count": trans_count,
        "rev_count": rev_count,
        "review_disabled_note": i18n.tr("当前任务未启用独立审校") if skipped else "",
        "book_title": bench.title_label.text() or "—",
        "tray_subtitle": tray_sub,
        "delivered": deliver_ready,
        "health_counts": health,
        "percent": percent,
        "zone_labels": zone_labels,
    }
