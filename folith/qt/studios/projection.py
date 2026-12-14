"""Pure read-only projection from WorkbenchView state to Living Studio panoramic seats."""
from __future__ import annotations

from .. import i18n
from .scene import SeatState


def _batch_concurrency(bench) -> tuple[int, list[int], int, int, bool]:
    """Derive configured concurrency (1..4), real in-flight batch IDs, and batch totals.

    Reads core's ``runtime["stage_progress"]["in_flight"]`` rather than guessing.
    """
    state = bench._state or {}
    plan = state.get("batch_plan") or {}
    runtime = bench._last_runtime or {}
    stage_progress = runtime.get("stage_progress") or {}
    status = str(runtime.get("status") or "")
    running = status in ("running", "waiting_external", "starting")
    stage_id = str(runtime.get("stage_id") or runtime.get("stage") or "")
    unit = str(stage_progress.get("unit") or "")

    in_translation_stage = (
        running
        and not state.get("p2_done")
        and stage_id not in ("understanding", "review", "delivery", "export")
    )
    raw_in_flight = stage_progress.get("in_flight") or ()
    if in_translation_stage and unit in ("", "批次"):
        in_flight = [int(x) for x in raw_in_flight if isinstance(x, (int, float))]
    else:
        in_flight = []

    cfg_conc = plan.get("concurrency")
    if cfg_conc is None:
        cfg_conc = (state.get("pipeline_config") or {}).get("translation_concurrency")
    try:
        conc = int(cfg_conc) if cfg_conc is not None else 1
    except (TypeError, ValueError):
        conc = 1
    count = max(1, min(4, max(conc, len(in_flight))))
    stage_completed = int(stage_progress.get("completed") or 0) if unit == "批次" else 0
    stage_total = int(stage_progress.get("total") or 0) if unit == "批次" else 0
    return count, in_flight, stage_completed, stage_total, in_translation_stage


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


def _role_connections(bench) -> tuple[str, str]:
    """Return (translator_connection, reviewer_connection) from real task records.

    Reuses ``runtime["active_connection"]`` (and the task's persisted ``pipeline_config``
    before the first runtime tick), never the unrelated settings dialog ``bench.config``.
    """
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
    trans_conn, review_conn = _role_connections(bench)

    review = {} if loading else bench.review_panel.view()
    must = int((review.get("group_counts") or {}).get("must") or 0)
    skipped = (review.get("readiness") or {}).get("status") == "not_required"
    terms_view = {} if loading else (bench.terms_panel._view or {})
    term_rows = None if loading else terms_view.get("rows")
    term_count = len(term_rows) if term_rows is not None else None
    preview = {} if loading else (bench._delivery_preview or {})
    snapshot = preview.get("snapshot") or {}

    # Delivery state: ONLY snapshot.current proves a frozen delivered artifact exists!
    delivered = bool(snapshot.get("current"))
    deliver_blocked = bool(not loading and blocking and not delivered)
    deliver_diverged = bool(snapshot.get("diverged") and not delivered)
    can_freeze = bool(preview.get("can_deliver") and not deliver_blocked and not delivered)

    trans_count, in_flight, stage_completed, stage_total, in_translation = _batch_concurrency(bench)
    rev_count = _review_concurrency(bench, skipped and must == 0)

    # Separate true translation coverage (%) from 5-bucket chapter health bar!
    translated_rows = sum(1 for r in rows if r.target.strip())
    percent = round(100 * translated_rows / total_rows) if total_rows else 0
    all_translated = total_rows > 0 and translated_rows >= total_rows

    health = [0, 0, 0, 0, 0]
    for ch in chapters:
        for i in range(5):
            health[i] += ch.counts[i]
    if sum(health) == 0 and total_rows > 0:
        health = [translated_rows, 0, 0, 0, max(0, total_rows - translated_rows)]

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
        connection=trans_conn,
        progress_text=i18n.tr("建档中") if arch_working else (i18n.tr("已建档") if arch_done else i18n.tr("待开始")),
        sample_source=bench.title_label.text(),
        sample_target=i18n.tr("大纲、任务摘要与译前配置已就绪，点击可查看完整任务详情。"),
        target_page="details",
        phase_offset=0.0,
    ))

    # 2. Terminologist (术语专员) — clear stale previous-job terms while loading, read `preferred`!
    terms_pending = 0 if loading else int(terms_view.get("pending_count") or 0)
    terms_blocked = False if loading else bool(bench._terms_blocked)
    terms_badge = (
        i18n.tr("待确认 {v0}", v0=terms_pending) if terms_blocked
        else (f"✓ {term_count}" if term_count else "")
    )
    first_term = term_rows[0] if (not loading and term_rows) else {}
    term_src = str(first_term.get("source") or "").strip() if isinstance(first_term, dict) else ""
    term_pref = (
        str(first_term.get("preferred") or first_term.get("target") or "").strip()
        if isinstance(first_term, dict) else ""
    )
    seats.append(SeatState(
        seat_id="terms",
        role="terms",
        title=i18n.tr("术语专员"),
        pill=i18n.tr("术语 · {status}", status=str(term_count) if term_count is not None else "—"),
        activity="needs_chief" if terms_blocked else "idle",
        tone="attention" if terms_blocked else ("done" if term_count else "idle"),
        badge=terms_badge,
        badge_tone="attention" if terms_blocked else "done",
        scope="—" if loading else i18n.tr("已收录术语 {n} 条", n=term_count if term_count is not None else "—"),
        connection=trans_conn,
        progress_text="—" if loading else (i18n.tr("待确认") if terms_blocked else i18n.tr("已同步")),
        sample_source="—" if loading else (term_src or i18n.tr("项目术语表与专名约束")),
        sample_target="—" if loading else (
            term_pref or i18n.tr("已锁定的核心译名会自动注入各并行译员批次。")
        ),
        target_page="terms",
        phase_offset=0.2,
    ))

    # 3. Dynamic 1..4 Parallel Translator Seats — truthful to stage_progress.in_flight (no fake slices!)
    for i in range(trans_count):
        name = i18n.tr("译员 {n}", n=i + 1) if trans_count > 1 else i18n.tr("译员")
        batch_no = in_flight[i] if i < len(in_flight) else None
        if batch_no is not None:
            active = True
            pill = i18n.tr("{name} · #{batch}", name=name, batch=batch_no)
            progress_text = i18n.tr("处理批次 #{b}", b=batch_no)
            scope = (
                i18n.tr("在途批次 #{b} · 已完成 {c}/{t} 批次", b=batch_no, c=stage_completed, t=stage_total)
                if stage_total > 0
                else i18n.tr("在途批次 #{b} · 全书已译 {done}/{total} 段",
                             b=batch_no, done=translated_rows, total=total_rows)
            )
            sample_target = i18n.tr(
                "当前处理批次 #{b}，共 {k} 路在途（并发上限 {n} 路）。进入工作台可查看各段实时译文。",
                b=batch_no, k=len(in_flight), n=trans_count,
            )
        elif in_translation and not in_flight and i == 0:
            active = True
            pill = i18n.tr("{name} · 翻译中", name=name)
            progress_text = i18n.tr("翻译中")
            scope = i18n.tr("翻译工区 · 并发配置 {n} 路 · 已译 {done}/{total} 段",
                            n=trans_count, done=translated_rows, total=total_rows)
            sample_target = i18n.tr(
                "翻译任务运行中（配置并发 {n} 路）；进入工作台可实时查看已落盘译文。", n=trans_count
            )
        else:
            active = False
            pill = (
                i18n.tr("{name} · 已完成", name=name) if all_translated
                else i18n.tr("{name} · 待机", name=name)
            )
            progress_text = i18n.tr("已完成") if all_translated else i18n.tr("待机")
            scope = i18n.tr("翻译工区 · 并发配置 {n} 路 · 已译 {done}/{total} 段",
                            n=trans_count, done=translated_rows, total=total_rows)
            sample_target = (
                i18n.tr("全书译文已全部就绪，可进入工作台审阅或精修。")
                if all_translated
                else i18n.tr("当前该工位未分配在途批次（并发配置 {n} 路）；进入工作台可查看或编辑段落。", n=trans_count)
            )

        seats.append(SeatState(
            seat_id=f"translate-{i}",
            role="translate",
            title=name,
            pill=pill,
            activity="working" if active else "idle",
            tone="active" if active else ("done" if all_translated else "idle"),
            badge="",
            badge_tone="active",
            scope=scope,
            connection=trans_conn,
            progress_text=progress_text,
            sample_source=i18n.tr(
                "全书译文进度：{done}/{total} 段（{pct}%）",
                done=translated_rows, total=total_rows, pct=percent,
            ),
            sample_target=sample_target,
            segment_index=None,
            target_page="translate",
            phase_offset=(i * 0.25) % 1.0,
        ))

    # 4. Dynamic 0..2 Parallel Reviewer Seats — uses independent reviewer connection!
    unhandled = [item for item in (bench._review_items or ())
                 if item.get("list_group") == "must" and not item.get("handled")]
    stage_id = str(runtime.get("stage_id") or runtime.get("stage") or "")
    review_running = running and (stage_id == "review" or bool(bench._state.get("p2_done")))
    for i in range(rev_count):
        name = i18n.tr("审校 {n}", n=i + 1) if rev_count > 1 else i18n.tr("审校")
        assigned = unhandled[i] if i < len(unhandled) else None
        is_primary_alert = (i == 0 and must > 0)
        rev_working = review_running and not is_primary_alert and i == 0
        seg_idx = assigned.get("segment_index") if isinstance(assigned, dict) else None
        row = bench._rows_by_index.get(seg_idx) if isinstance(seg_idx, int) else None
        reason = str(assigned.get("reason") or "") if isinstance(assigned, dict) else ""

        seats.append(SeatState(
            seat_id=f"review-{i}",
            role="review",
            title=name,
            pill=i18n.tr("{name} · {count} 待核", name=name, count=must) if is_primary_alert else name,
            activity="needs_chief" if is_primary_alert else ("working" if rev_working else "idle"),
            tone="attention" if is_primary_alert else (
                "active" if rev_working else ("done" if started and must == 0 and not loading else "idle")
            ),
            badge="!" if is_primary_alert else "",
            badge_tone="attention",
            scope=i18n.tr("共享审校队列 · 必须处理 {v0}", v0=must) if is_primary_alert else i18n.tr("独立审校复核"),
            connection=review_conn,
            progress_text=i18n.tr("{count} 待核", count=must) if is_primary_alert else (
                i18n.tr("审校中") if rev_working else i18n.tr("待机")
            ),
            sample_source=row.source_preview if row else i18n.tr("共享审校队列"),
            sample_target=reason or (row.target_preview if row else i18n.tr("当前无必须处理的审校问题。")),
            segment_index=seg_idx if isinstance(seg_idx, int) else None,
            target_page="review",
            phase_offset=0.15 + i * 0.35,
        ))

    # 5. Delivery Specialist (交付专员 -> walks to Chief's Desk ONLY when snapshot.current is True!)
    deliver_pill = (
        i18n.tr("交付 · {count} 项阻断", count=blocking) if deliver_blocked
        else i18n.tr("交付 · 已送达") if delivered
        else i18n.tr("交付 · 当前稿已变更") if deliver_diverged
        else i18n.tr("交付 · 可冻结") if can_freeze
        else i18n.tr("交付 · 待预检")
    )
    deliver_tone = (
        "error" if deliver_blocked
        else "done" if delivered
        else "attention" if deliver_diverged
        else "active" if can_freeze
        else "idle"
    )
    deliver_progress_text = (
        i18n.tr("有阻断项") if deliver_blocked
        else i18n.tr("已递交至总编桌") if delivered
        else i18n.tr("当前稿已变更") if deliver_diverged
        else i18n.tr("待冻结交付") if can_freeze
        else i18n.tr("待命")
    )
    deliver_sample = (
        i18n.tr("成品稿件已递交至前景总编席，点击桌上的稿件即可翻开完整工作台。") if delivered
        else i18n.tr("预检已通过，尚未冻结交付快照；请前往交付页冻结成稿。") if can_freeze
        else i18n.tr("译审与预检完成后，冻结交付即可由交付专员将成稿递送到总编桌。")
    )
    seats.append(SeatState(
        seat_id="deliver",
        role="deliver",
        title=i18n.tr("交付专员"),
        pill=deliver_pill,
        activity="needs_chief" if deliver_blocked else "idle",
        tone=deliver_tone,
        badge="!" if deliver_blocked else ("✓" if delivered else ""),
        badge_tone="error" if deliver_blocked else "done",
        scope=i18n.tr("交付预检、成品封装与工作报告"),
        connection=i18n.tr("本地格式导出引擎"),
        progress_text=deliver_progress_text,
        sample_source=bench.title_label.text(),
        sample_target=deliver_sample,
        target_page="deliver",
        phase_offset=0.5,
    ))

    # Zone headers reflecting real concurrency & delivery state
    zone_labels = {
        "plan": i18n.tr("建档 · 术语"),
        "translate": (
            i18n.tr("翻译工区 · {k}/{n} 路在途", k=len(in_flight), n=trans_count)
            if in_flight and trans_count > 1
            else (i18n.tr("翻译工区 · {n} 路并行", n=trans_count) if trans_count > 1 else i18n.tr("翻译工区"))
        ),
        "review": (
            i18n.tr("审校工区 · {n} 路并行", n=rev_count) if rev_count > 1
            else i18n.tr("审校工区")
        ),
        "deliver": i18n.tr("交付台 → 总编桌") if delivered else i18n.tr("交付装帧台"),
    }

    tray_sub = (
        i18n.tr("已递交成稿 · 点此翻开工作台") if delivered
        else i18n.tr("预检已通过 · 点此前往冻结交付") if can_freeze
        else i18n.tr("点此翻开工作台精修")
    )

    return {
        "seats": seats,
        "trans_count": trans_count,
        "rev_count": rev_count,
        "review_disabled_note": i18n.tr("当前任务未启用独立审校") if (skipped and must == 0) else "",
        "book_title": bench.title_label.text() or "—",
        "tray_subtitle": tray_sub,
        "delivered": delivered,
        "health_counts": health,
        "percent": percent,
        "zone_labels": zone_labels,
    }
