"""Small main-window helpers for the preparation and source-update flows.

The window owns presentation and orchestration only; these helpers live outside
it so the line-budget ratchet keeps that giant module from growing.  They still
send every mutation through :mod:`folith.qt.adapter` and every user-visible
string through :mod:`folith.qt.i18n`, so behaviour matches the window code they
replaced.
"""
from __future__ import annotations

from . import i18n


def _dismiss_prepare_tip(window) -> None:
    marks = getattr(window, "_coach", None)
    if marks is not None and marks.showing() == "prepare":
        marks.close()


def apply_setup_and_dismiss_prepare_tip(window, job_id: str, setup: dict) -> None:
    """Apply the preparation payload and retire the prepare tip on start."""
    from . import adapter

    adapter.apply_task_setup(window.config, job_id, setup)
    _dismiss_prepare_tip(window)


def persist_pending_setup(window, job_id: str) -> bool:
    """Persist the preparation panel before the top Translate action.

    The panel's Start button already does this; the top action used to skip
    it.  A failure must stop the launch: silently starting without the
    chosen project/segmentation is exactly the bug this path exists to
    prevent.
    """
    from . import adapter

    pending_state = adapter.load_state(job_id)
    if pending_state.get("p1_done") or pending_state.get("pipeline_config"):
        _dismiss_prepare_tip(window)
        return True
    panel = getattr(window.workbench, "setup_panel", None)
    panel_view = getattr(panel, "_view", None) or {}
    if panel is None or str(panel_view.get("job_id") or "") != job_id \
            or panel_view.get("started"):
        _dismiss_prepare_tip(window)
        return True
    # The panel is filled from the task; applying an untouched payload
    # would replace import-declared delivery choices with panel defaults.
    # Persist only when the user actually edited a preparation field.
    payload = panel.payload()
    saved_project = str(pending_state.get("project_id") or "")
    picked_project = str(payload.get("project_id") or "")
    dirty = set(getattr(panel, "_dirty", None) or ())
    if not dirty and picked_project == saved_project:
        _dismiss_prepare_tip(window)
        return True
    try:
        adapter.apply_task_setup(
            window.config, job_id, payload,
            # Project/segmentation/strategy edits must not rewrite the
            # imported delivery declaration.  Only an explicit delivery
            # edit may update it.
            persist_delivery=("delivery" in dirty),
            # A project-only pick must not write the panel's untouched
            # strategy defaults over the task's import-time configuration.
            persist_strategy=("strategy" in dirty))
    except adapter.AdapterError as exc:
        window._failure(i18n.tr('无法保存译前设置'), str(exc))
        return False
    _dismiss_prepare_tip(window)
    return True


def source_update_confirmation_text(payload: dict, summary: dict) -> str:
    """Build the source-update confirmation line, including the non-body note."""
    from . import adapter

    line = i18n.tr(
        '{v0} 段不变、{v1} 段变更、{v2} 段新增、{v3} 段删除、{v4} 段需人工确认。',
        v0=summary.get("unchanged_count", 0),
        v1=summary.get("changed_count", 0),
        v2=summary.get("added_count", 0),
        v3=summary.get("deleted_count", 0),
        v4=summary.get("suspected_count", 0))
    note = adapter.source_update_summary_line(payload)
    return f"{line}\n{note}" if note else line
