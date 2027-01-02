"""Review-page rendering helper (#1009 OC-312).

Kept out of ``views.py`` (line-budgeted) so the view only carries the lazy
call site.  The hidden review page must not do any work until it is shown; the
page switch calls back into the view to render once from the already-loaded
worker projection.
"""
from __future__ import annotations

from . import adapter, render_guard


def review_facts_live(view) -> bool:
    """Whether the review projection must stay fresh for this view.

    The visible review page always needs it.  The studio panorama also reads
    review facts (待核数 / blocking / ``view()``) while its review tab is
    hidden, so those saves render facts in hidden mode without rebuilding the
    review list.  Ordinary hidden review pages keep skipping entirely.
    """
    if view.review_panel._is_page_active():
        return True
    studio = getattr(view, "studio", None)
    return bool(studio is not None and studio.in_panorama())


def render_review(view, *, allow_hidden: bool = False) -> None:
    """Render the review data; hidden pages skip unless explicitly needed.

    ``allow_hidden=True`` is used by the synchronous full-refresh path so the
    stage gate / current-segment attention list never keep stale review facts
    when the review tab itself is not on screen.  ``ReviewPanel.apply`` keeps
    its own hidden mode (no list rebuild), while worker-deferred save
    projections continue to skip the hidden page entirely.
    """
    if not allow_hidden and not view.review_panel._is_page_active():
        return
    key = (view.job_id, view._domain_version("review"))
    if key == view._review_key:
        return
    with render_guard.protect(
            view.review_panel, "review",
            remember=lambda: setattr(view, "_review_key", key)):
        prepared = getattr(view, "_prepared_review", None)
        view._prepared_review = None
        review_view = (prepared[1] if prepared is not None and prepared[0] is view._state
                       else view._models.get("review"))
        if review_view is None:
            review_view = adapter.review_queue(view.job_id, view._state)
    review_view = review_view or {}
    view._review_items = list(review_view.get("queue_items") or [])
    view._review_items_by_segment = view._index_segment_records(
        item for item in view._review_items if item.get("kind") == "finding")
    # 原文可能刚被改过（补读 / 重新扫描）：定位要按新的状态来。
    view.review_panel.set_source_state(view._state or {})
    view.terms_panel.set_review_items(view._review_items)
    view.review_panel.apply(
        {**review_view, "delivery_blockers": view.blocking_count()} if review_view else review_view)
