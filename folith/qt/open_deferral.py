"""#454: keep the three open-path hotspots off the GUI thread's first frame.

The workbench used to do three expensive things inside ``WorkbenchView.load``:

* count every row of the document (the incremental word count, ~88 ms on a
  10,000-segment book);
* build the delivery preview, which fingerprints every finding (~0.6 s in the
  10,000-segment measurement);
* re-enter the row pipeline from ``inline_editor.hide_all`` through the focus
  change Qt performs when a focused widget is hidden (P2-0r2: +3.0 s per run).

None of it is visible on the frame the task opens with (the open path lands on
the translation page), so the first two are deferred to the next event-loop turn
and the third is guarded.  The bodies live here so ``views.py`` - one of the four
files with a line budget - only carries the call sites.
"""
from __future__ import annotations

from typing import Any


def hide_inline_editor(view: Any) -> None:
    """Hide the floating editor without letting the focus change select a row.

    ``hide_all`` hands focus back to the table; Qt then walks the tab chain,
    which used to fire ``currentRowChanged`` and re-enter
    ``_row_selected → _load_selected_row → _render_segment_detail`` for a row the
    user never picked.  The same flag the programmatic selection paths use makes
    the hide a no-op for that chain.
    """
    was_syncing = view._syncing_segment_selection
    view._syncing_segment_selection = True
    try:
        view.inline_editor.hide_all()
    finally:
        view._syncing_segment_selection = was_syncing


def defer_word_count(view: Any) -> None:
    """Schedule the whole-document count for after the first paint (#454-1)."""
    from PySide6.QtCore import QTimer

    view._word_count = None
    QTimer.singleShot(0, view, lambda: recount_words(view))


def recount_words(view: Any) -> None:
    """Count every row once the first frame is out; skip a stale job."""
    from folith import word_count

    key = (view.job_id, view._domain_version("counts"), len(view._all_rows))
    if key != view._word_count_key or view._word_count is not None or not view._all_rows:
        return
    view._word_count = word_count.document_count(view._all_rows)
    view._sync_word_count(view._word_count)


def defer_delivery_preview(view: Any) -> None:
    """Schedule the delivery preview for after the first paint (#454-3)."""
    from PySide6.QtCore import QTimer

    view._delivery_preview_pending = view.job_id
    QTimer.singleShot(0, view, lambda: run_deferred_delivery_preview(view))


def run_deferred_delivery_preview(view: Any) -> None:
    """Run the deferred preview unless the view moved to another job meanwhile."""
    pending = getattr(view, "_delivery_preview_pending", None)
    view._delivery_preview_pending = None
    if pending is None or pending != view.job_id:
        return
    view._render_delivery(force=True)
    # Delivery readiness drives the header stage bar ("冻结并交付") and footer;
    # re-sync them as soon as the deferred preview lands instead of waiting for
    # the next periodic poll (#454 / CX-133).
    view._render_stage()
    view._sync_stage_footer()


def mark_open(view: Any) -> None:
    """Remember that this view just opened a job (#454-3)."""
    view._defer_delivery_once = True


def _has_precomputed_delivery(view: Any) -> bool:
    """True when background projection already computed the delivery preview."""
    models = getattr(view, "_models", None) or {}
    if models.get("delivery") is not None:
        return True
    prepared = getattr(view, "_prepared_delivery", None)
    return prepared is not None and prepared[0] is getattr(view, "_state", None)


def take_open_preview(view: Any) -> bool:
    """True once per opened job: consume the deferred first delivery preview.

    ``load`` marks the token; every later ``_render_delivery`` on the same job
    runs inline so the panel is never left stale.
    """
    if not getattr(view, "_defer_delivery_once", False):
        return False
    view._defer_delivery_once = False
    defer_delivery_preview(view)
    return True


def render_or_defer_delivery(view: Any, *, force: bool = False) -> None:
    """Defer only when rendering would compute delivery preview on the GUI thread.

    On the normal ``MainWindow.open_job`` path, the background projection worker
    already computed ``models["delivery"]``.  Applying that precomputed result
    inline keeps both the delivery panel and the header stage action ready right
    when the open finishes without running fingerprinting on the GUI thread.
    """
    if getattr(view, "_defer_delivery_once", False):
        view._defer_delivery_once = False
        if not _has_precomputed_delivery(view):
            defer_delivery_preview(view)
            return
    view._render_delivery(force=force)
