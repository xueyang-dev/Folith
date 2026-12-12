"""Window-side plumbing for the low-risk auto-confirm switch (#474).

The review panel only emits the intent; the switch is persisted through the
adapter and its guard lives in :mod:`folith.review_queues`.
"""
from __future__ import annotations

from . import adapter, i18n


def set_auto_confirm(window, enabled: bool) -> None:
    job_id = getattr(window, "_current_job_id", "")
    if not job_id:
        return
    try:
        adapter.set_low_risk_auto_confirm(job_id, enabled)
    except (adapter.AdapterError, ValueError, RuntimeError) as exc:
        window._failure(i18n.tr('无法切换低风险自动确认'), str(exc))
        return
    window._notice(
        i18n.tr('已开启低风险自动确认；自动确认的段会在交付清单里单列。')
        if enabled else i18n.tr('已关闭低风险自动确认。'))
    window.refresh_workbench(force=True)
