"""Saved-edit row update and delivery invalidation for the workbench (#1009/#1045).

These helpers were extracted verbatim from ``views.py`` so the post-save
projection/incremental path can stay small and testable without growing the
line-budgeted view module.
"""
from __future__ import annotations

import dataclasses
import time
from typing import Any

from . import adapter, i18n, workbench_footer
from . import _save_timing


def cache_blocking_items(view, models: dict) -> None:
    """Reuse worker-computed blocking items so the view need not recompute them."""
    if "blocking_items" in models and isinstance(models["blocking_items"], list):
        view._blocking_items_cached = list(models["blocking_items"])
        view._blocking_cached = len(view._blocking_items_cached)
        version = models.get("blocking_state_version")
        view._blocking_state_version = (
            version if version is not None
            else blocking_state_version(getattr(view, "_state", None)))


def clear_blocking_cache(view, models: dict | None = None) -> None:
    """Drop the cached blocking count/items, and the carried model when asked."""
    view._blocking_cached = None
    view._blocking_items_cached = None
    view._blocking_state_version = None
    if models is not None:
        models.pop("blocking_items", None)
        models.pop("blocking_state_version", None)


def blocking_state_version(state) -> tuple:
    """Cheap state version marker matching ``next_step``'s contract."""
    from folith.application.next_step import blocking_state_version as version

    return version(state)


def _group_review_items(review: Any) -> dict:
    grouped: dict[int, list] = {}
    for item in (review or {}).get("queue_items") or ():
        if (isinstance(item, dict)
                and item.get("kind") == "finding"
                and isinstance(item.get("segment_index"), int)):
            grouped.setdefault(item["segment_index"], []).append(item)
    return grouped


def attach_projection_facts(models: dict, state, review_active: bool = True) -> dict:
    """Attach worker-computed blocking version and review digest to models."""
    if isinstance(models, dict):
        try:
            models["blocking_state_version"] = blocking_state_version(state)
        except Exception:  # noqa: BLE001 - next_step falls back to scanning
            pass
        if isinstance(models.get("review"), dict):
            models["_review_items_by_segment"] = _group_review_items(
                models["review"])
    return attach_review_digest(models, review_active)


def attach_review_digest(models: dict, enabled: bool = True) -> dict:
    """Attach the review view's content digest on the projection worker."""
    if not enabled or not isinstance(models, dict):
        return models
    view = models.get("review")
    if not isinstance(view, dict) or isinstance(view.get("_view_digest"), str):
        return models
    try:
        from . import review_panel
        models["review"] = {
            **view, "_view_digest": review_panel.view_content_digest(view)}
    except Exception:  # noqa: BLE001 - the panel falls back to hashing
        pass
    return models


def loading_preview(state: dict) -> dict:
    """Provisional delivery verdict shown while the background warm-up runs."""
    return {
        "status_label": i18n.tr("正在检查…"),
        "delivery_status": str((state or {}).get("delivery_status") or "draft"),
        "blocking_count": 0,
        "can_deliver": False,
        "can_accept_risk": False,
        "validation_status": "",
        "review_required": False,
        "review_gate_required": False,
        "review_gate_ready": False,
        "issues": [],
        "snapshot": {"latest_version": None, "current": False,
                     "diverged": False, "integrity": False},
    }


def apply_delivery_preview(view, job_id: str, state: dict, preview: dict) -> bool:
    """Paint a warm-up delivery preview without rebuilding the other panels."""
    started = _save_timing.start_active()
    if view.job_id != job_id or view._state is not state:
        return False
    view._models = dict(view._models or {})
    view._models["delivery"] = preview
    view._delivery_owned_by_background = True
    view._render_delivery(force=True)
    view._render_runtime()
    view._render_stage()
    view._sync_stage_footer()
    _save_timing.record_active("projection.apply_delivery_preview", started)
    return True


def _apply_save_status(view, text: str) -> None:
    text = str(text or "")
    if getattr(view, "_save_status", "") == text:
        return
    view._save_status = text
    workbench_footer.sync_save_state(view)      # 翻译页的底栏写着保存状态
    if text and view.current_page_id() == "translate":
        return                                  # 底栏已经说了，顶栏不用动，也不用重画
    if text:
        view.run_status.setVisible(True)
        view.run_status.set_state(tone=view.run_status.track.tone() or "idle",
                                  line=text, quiet=True)
        # 只换文字：进度条该不该在，由 ``_render_runtime`` 决定（已完成的任务没有）。
    else:
        view._render_runtime()


def set_save_status(view, text: str) -> None:
    """Lightweight top-bar save status; never locks editing or browsing."""
    started = _save_timing.start_active()
    _apply_save_status(view, text)
    _save_timing.record_active("projection.set_save_status", started)


def update_window_save_status(window, text: str) -> None:
    """Apply save status + delayed clear without nested timing layers."""
    from PySide6.QtCore import QTimer

    text = str(text or "")
    window._save_status_token = getattr(window, "_save_status_token", 0) + 1
    token = window._save_status_token
    view = getattr(window, "workbench", None)
    if view is None:
        return
    _apply_save_status(view, text)
    if text == i18n.tr('已保存'):
        def clear() -> None:
            if token == getattr(window, "_save_status_token", 0):
                _apply_save_status(window.workbench, "")
        QTimer.singleShot(1500, window, clear)


def sync_inline_footer(view) -> bool:
    """The editor save bar: dirty/draft, saving, or briefly saved (#1009)."""
    started = _save_timing.start_active()
    from . import style as style_module

    row = view._rows_by_index.get(view._current_index)
    has_draft = bool(row and row.has_draft)
    stale = bool(row and row.stale_draft)
    pending = view._current_index in getattr(view, "_pending_saved", {})
    ack = getattr(view, "_saved_ack", None) == (view.job_id, view._current_index)
    visible = bool(view._dirty or has_draft or pending or ack)
    if stale:
        text = i18n.tr('⚠ 草稿基于旧译文')
    elif pending:
        text = i18n.tr('正在保存…')
    elif ack:
        text = i18n.tr('已保存')
    elif view._dirty or has_draft:
        text = i18n.tr('● 未保存')
    else:
        text = ""
    state_label = view.inline_editor.state_label
    if state_label.text() != text:
        state_label.setText(text)
    error_value = "true" if stale else "false"
    if state_label.property("error") != error_value:
        state_label.setProperty("error", error_value)
        style_module.repolish(state_label)
    discard = view.discard_draft_button
    if discard.isHidden() == bool(has_draft):
        discard.setVisible(has_draft)
    was = view.inline_editor.footer.isVisibleTo(view.inline_editor)
    if was != visible:
        view.inline_editor.set_footer_visible(visible)
        view._place_inline_editor()
    _save_timing.record_active("projection.sync_inline_footer", started)
    return was != visible


def mark_saved(view, index: int) -> None:
    """Briefly acknowledge a durable save in the editor footer (#1009)."""
    view._save_errors = getattr(view, "_save_errors", {})
    view._save_errors.pop(int(index), None)
    view._saved_ack = (view.job_id, int(index))
    if view._current_index == int(index):
        sync_inline_footer(view)

    def clear() -> None:
        if getattr(view, "_saved_ack", None) != (view.job_id, int(index)):
            return
        window = view.window()
        if _worker_busy(window):
            from PySide6.QtCore import QTimer
            QTimer.singleShot(100, view, clear)
            return
        view._saved_ack = None
        if view._current_index == int(index):
            sync_inline_footer(view)

    from PySide6.QtCore import QTimer
    QTimer.singleShot(1500, view, clear)


def save_failed(view, index: int, message: str) -> None:
    """Keep the failed text as a draft and make the failure visible (#1009)."""
    started = _save_timing.start_active()
    index = int(index)
    errors = getattr(view, "_save_errors", None)
    if errors is None:
        errors = view._save_errors = {}
    errors[index] = str(message or "")
    text = view._pending_saved.pop(index, None)
    if getattr(view, "_saved_ack", None) == (view.job_id, index):
        view._saved_ack = None
    row = view._rows_by_index.get(index)
    pairs = (getattr(view, "_state", None) or {}).get("pairs") or []
    pair = pairs[index] if 0 <= index < len(pairs) and isinstance(pairs[index], dict) else None
    if row is not None and pair is not None:
        updated = dataclasses.replace(
            row,
            target=str(pair.get("target") or ""),
            status=adapter._pair_status(pair),
            reviewed=bool(pair.get("reviewed")),
            human_edited=bool(pair.get("human_edited")),
            has_draft=bool(text),
            draft_text=str(text or ""),
            stale_draft=False,
        )
        view._rows_by_index[index] = updated
        view._rows_by_uid[updated.segment_uid] = updated
        if 0 <= index < len(view._all_rows) and view._all_rows[index].index == index:
            view._all_rows[index] = updated
        position = view._pos_by_index.get(index)
        if position is not None:
            view._rows[position] = updated
            view._segment_model.update_rows(view._rows, [position])
            view._schedule_row_heights(positions=[position])
    if view._current_index == index:
        view._render_segment_detail()
    _save_timing.record_active("projection.save_failed", started)


def apply_saved_edit(view, index: int, state: dict) -> None:
    """Adopt one persisted edit in the grid without rebuilding the document.

    The save worker returns the authoritative state; only this row and the
    delivery gate's validity change immediately.  The whole-document review
    and delivery projections are refreshed by the background projection
    worker and applied through :meth:`apply_projection`.
    """
    pairs = state.get("pairs") or []
    if not (0 <= index < len(pairs)) or not isinstance(pairs[index], dict):
        return
    started = _save_timing.start_active()
    pending = getattr(view, "_saved_delta_indexes", None)
    if pending is None:
        pending = view._saved_delta_indexes = []
    if index not in pending:
        pending.append(index)
    pair = pairs[index]
    row = view._rows_by_index.get(index)
    if row is not None:
        updated = dataclasses.replace(
            row,
            target=str(pair.get("target") or ""),
            status=adapter._pair_status(pair),
            reviewed=bool(pair.get("reviewed")),
            human_edited=bool(pair.get("human_edited")),
            has_draft=False,
            draft_text="",
            stale_draft=False,
        )
        if index in view._pending_saved:
            updated = view._with_pending_save(updated)
        position = view._pos_by_index.get(index)
        if view._filters_active():
            for offset, current in enumerate(view._all_rows):
                if current.index == index:
                    view._all_rows[offset] = updated
                    break
            view._rows_by_index[index] = updated
            view._rows_by_uid[updated.segment_uid] = updated
            view._render_segments()
        elif position is not None and view._apply_row_delta([updated], [position]):
            view._segment_model.update_rows(view._rows, [position])
            view._schedule_row_heights(positions=[position])
            view._sync_drafts_banner()
            view._sync_selection_count()
            if view._current_index == index and not view.has_unsaved_editor_text():
                render_saved_detail(view, index, state)
    view._mark_delivery_stale(clear_blocking=False)
    _save_timing.record_active("projection.apply_saved_edit", started)


def _set_label_text(label, text: str) -> None:
    if label is not None and label.text() != text:
        label.setText(text)


def fact_terms_text(view, pair_now: dict) -> str:
    """The translated-term summary shown in the inspector facts row."""
    # `core.translation_terms_for_pair` returns [(source, target, kind), …],
    # not dicts; accepting both keeps old synthetic states readable.
    terms = (adapter.core.translation_terms_for_pair(view._state, pair_now)
             if pair_now.get("glossary_entry_ids") else [])
    labels = []
    for item in terms[:6]:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            labels.append(f"{item[0]} → {item[1]}")
        elif isinstance(item, dict):
            labels.append(str(item.get("target") or item.get("source") or ""))
        else:
            labels.append(str(item))
    return "、".join(label for label in labels if label) or "—"


def segment_status_info(view, row, position: int):
    """Shared status-line text/tone and source label for full and saved detail."""
    from folith.qt import views as _views

    readonly = adapter.segment_is_readonly(view._state, row.index)
    status_text = (i18n.tr("正在保存…") if row.index in view._pending_saved
                   else row.status)
    parts = [f"{position + 1}/{len(view._rows)}" if position >= 0 else "—",
             status_text]
    if readonly:
        parts.append(i18n.tr("已锁定（只读）"))
    if row.human_edited and row.status != i18n.tr("人工修改"):
        parts.append(i18n.tr("人工修改"))
    if row.has_draft:
        parts.append(i18n.tr("⚠ 草稿基于旧译文，提交会覆盖较新的文本")
                     if row.stale_draft else i18n.tr("有未提交草稿"))
    pairs_now = (view._state or {}).get("pairs") or []
    pair_now = pairs_now[row.index] if 0 <= row.index < len(pairs_now) else {}
    source_label, source_note = _views.translation_source_label(
        pair_now, human_edited=row.human_edited)
    error = (getattr(view, "_save_errors", {}) or {}).get(row.index)
    if error:
        return (" · ".join(parts) + " · " + i18n.tr('保存失败：{v0}', v0=error),
                "error", source_label, pair_now)
    text = " · ".join(parts)
    if source_note:
        text += " · " + source_note
    elif bool(pair_now.get("from_tm")) and not row.human_edited:
        text += " · " + i18n.tr('来自翻译记忆')
    return text, _views._segment_status_tone(row), source_label, pair_now


def render_saved_detail(view, index: int, state: dict | None = None) -> None:
    """Incremental detail update after one saved edit.

    Refresh everything derived from the saved row's target, human_edited,
    excluded/readonly state or status.  Source-only panels (terms, context, TM)
    wait for the projection refresh.
    """
    row = view._rows_by_index.get(index)
    if row is None:
        return
    from . import segment_lock_ui
    position = view._pos_by_index.get(index, -1)
    readonly = adapter.segment_is_readonly(view._state, row.index)
    segment_lock_ui.sync_action(view, row)
    editable = not row.excluded and not readonly
    view.target_edit.setReadOnly(readonly)
    view.submit_button.setEnabled(editable)
    view.copy_source_button.setEnabled(editable)
    view.review_button.setEnabled(not row.excluded)
    view.retranslate_button.setEnabled(editable)
    view.assist_retranslate.setEnabled(editable)
    view._sync_exclude_action(enabled=editable, excluded=bool(row.excluded))
    view._sync_structure_menu(row)
    view.restore_button.setVisible(bool(row.human_edited) and not row.excluded)
    status_text, tone, source_label, pair_now = segment_status_info(
        view, row, position)
    if view.segment_status.text() != status_text or view.segment_status.tone() != tone:
        view.segment_status.set_status(status_text, tone)
    _set_label_text(view.fact_state, row.status)
    _set_label_text(view.fact_review,
                    i18n.tr("已审校") if row.reviewed else i18n.tr("未审校"))
    _set_label_text(view.fact_source, source_label)
    record = view._excluded_by_index.get(row.index) or {}
    reason = str(record.get("reason") or "")
    excluded_text = (i18n.tr('已排除（{v0}）', v0=reason) if reason
                     else (i18n.tr("已排除") if row.excluded else i18n.tr("未排除")))
    _set_label_text(view.fact_excluded, excluded_text)
    _set_label_text(view.fact_terms, fact_terms_text(view, pair_now))
    analyzing = view._analyzing_index == row.index
    can_analyze = bool(str(row.target or "").strip()) and not row.excluded
    view.analyze_button.setEnabled(can_analyze and not analyzing)
    view.analyze_button.setText(i18n.tr('点评中…') if analyzing else i18n.tr('点评'))
    status_state = state if isinstance(state, dict) and state else view._state
    all_findings = view._findings_by_segment.get(row.index, [])
    open_count = sum(1 for item in all_findings if not item.get("resolved"))
    resolved_count = len(all_findings) - open_count
    queue = segment_review_items(view, row.index)
    decisions = adapter.segment_decisions(
        status_state, row.index, findings=all_findings,
        source_quality_blocked=bool(view._source_flags_by_segment.get(row.index)))
    view.attention_list.set_items(queue, decisions, resolved_count)
    attention = len(queue) + len(decisions)
    view.attention_label.setText(
        i18n.tr('需要注意 · {v0}', v0=attention) if attention
        else i18n.tr('需要注意'))
    view.attention_label.setVisible(bool(attention))
    view.attention_list.setVisible(bool(attention))
    try:
        candidates = adapter.segment_candidates(view.job_id, row.index, status_state)
    except Exception:  # noqa: BLE001 - candidates are optional hints
        candidates = []
    view.candidate_box.set_candidates(candidates)
    view._sync_operation_panel()
    view._decorate_current_row()


def _saved_row_rect(view, index: int):
    position = view._pos_by_index.get(index)
    if position is None:
        return None
    table = view.segment_list
    model = table.model()
    if position < 0 or position >= model.rowCount() or model.columnCount() <= 0:
        return None
    left = table.visualRect(model.index(position, 0))
    right = table.visualRect(model.index(position, model.columnCount() - 1))
    rect = left.united(right) if left.isValid() and right.isValid() else left
    return rect if rect.isValid() else None


def _worker_busy(window) -> bool:
    """True while a background save or projection may still hold the GIL."""
    if window is None:
        return False
    if (getattr(window, "_save_projection_in_flight", False)
            or getattr(window, "_save_projection_pending", None) is not None):
        return True
    pending = getattr(window, "edits_pending", None)
    return bool(pending()) if callable(pending) else False


def confirm_saved(view, index: int) -> None:
    """Acknowledge persistence in the row, repainting only that row."""
    from PySide6.QtCore import QTimer

    saved = view.row_delegate.saved

    def update_row() -> None:
        rect = _saved_row_rect(view, index)
        if rect is not None:
            view.segment_list.viewport().update(rect)

    def finished() -> None:
        if saved.get(index) != 1.0:
            return
        if _worker_busy(view.window()):
            QTimer.singleShot(40, view, finished)
            return
        saved.pop(index, None)
        update_row()

    saved[index] = 1.0
    update_row()
    QTimer.singleShot(400, view, finished)
    mark_saved(view, index)


def mark_delivery_stale(view, *, clear_blocking: bool = True) -> None:
    """Invalidate the visible delivery verdict until the worker recomputes it."""
    started = _save_timing.start_active()
    if clear_blocking:
        view._blocking_cached = None
        view._blocking_items_cached = None
        view._blocking_state_version = None
    view._delivery_preview = loading_preview(view._state)
    view._delivery_rendered = False
    view._delivery_key = ()
    view._delivery_state = None
    view._delivery_preview_at = time.monotonic()
    view._delivery_owned_by_background = True
    view._stage_action = None
    view.stage_action_button.setVisible(False)
    view.deliver_button.setEnabled(False)
    view.risk_button.setEnabled(False)
    view.delivery_label.set_status(i18n.tr("正在检查…"), "idle", "")
    _save_timing.record_active("projection.mark_delivery_stale", started)


def stage_review_view(view) -> dict:
    """Review facts for the stage bar, even while the review page is hidden."""
    models = getattr(view, "_models", None) or {}
    review = models.get("review")
    if isinstance(review, dict):
        return review
    return view.review_panel.view()


def segment_review_items(view, index: int) -> list:
    """Actionable review rows for the current segment without rendering review."""
    fresh = (view.review_panel._is_page_active()
             and getattr(view, "_review_key", None)
             == (view.job_id, view._domain_version("review")))
    if not fresh:
        models = getattr(view, "_models", None) or {}
        grouped = models.get("_review_items_by_segment")
        if not isinstance(grouped, dict) and isinstance(
                models.get("review"), dict):
            grouped = _group_review_items(models["review"])
            if isinstance(models, dict):
                models["_review_items_by_segment"] = grouped
        if isinstance(grouped, dict):
            return grouped.get(index, [])
    return view._review_items_by_segment.get(index, [])
