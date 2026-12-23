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
    view.inline_editor.state_label.setText(text)
    view.inline_editor.state_label.setProperty("error", "true" if stale else "false")
    style_module.repolish(view.inline_editor.state_label)
    view.discard_draft_button.setVisible(has_draft)
    was = view.inline_editor.footer.isVisibleTo(view.inline_editor)
    view.inline_editor.set_footer_visible(visible)
    if was != visible:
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
        if getattr(view, "_saved_ack", None) == (view.job_id, int(index)):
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
                view._render_segment_detail()
    view._mark_delivery_stale(clear_blocking=False)
    _save_timing.record_active("projection.apply_saved_edit", started)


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
