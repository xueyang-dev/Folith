"""Saved-edit row update and delivery invalidation for the workbench (#1009/#1045).

These helpers were extracted verbatim from ``views.py`` so the post-save
projection/incremental path can stay small and testable without growing the
line-budgeted view module.
"""
from __future__ import annotations

import dataclasses
import time

from . import adapter, i18n


def cache_blocking_items(view, models: dict) -> None:
    """Reuse worker-computed blocking items so the view need not recompute them."""
    if "blocking_items" in models and isinstance(models["blocking_items"], list):
        view._blocking_items_cached = list(models["blocking_items"])
        view._blocking_cached = len(view._blocking_items_cached)


def clear_blocking_cache(view, models: dict | None = None) -> None:
    """Drop the cached blocking count/items, and the carried model when asked."""
    view._blocking_cached = None
    view._blocking_items_cached = None
    if models is not None:
        models.pop("blocking_items", None)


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
    view._mark_delivery_stale()


def mark_delivery_stale(view) -> None:
    """Invalidate the visible delivery verdict until the worker recomputes it."""
    view._blocking_cached = None
    view._blocking_items_cached = None
    view._delivery_preview = {
        "status_label": i18n.tr("正在检查…"),
        "delivery_status": str(view._state.get("delivery_status") or "draft"),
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
