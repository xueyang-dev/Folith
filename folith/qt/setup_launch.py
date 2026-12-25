"""Small main-window helpers for the preparation and source-update flows.

The window owns presentation and orchestration only; these helpers live outside
it so the line-budget ratchet keeps that giant module from growing.  They still
send every mutation through :mod:`folith.qt.adapter` and every user-visible
string through :mod:`folith.qt.i18n`, so behaviour matches the window code they
replaced.
"""
from __future__ import annotations

from . import i18n


def _persist_pending_usage_cap(window, job_id: str, state: dict,
                               panel) -> None:
    """Apply a snapshotted default usage cap before the worker starts.

    The prepare panel normally resolves and saves it as soon as the async
    estimate lands; this covers the narrow case where Start is clicked before
    that background read returns.  Never turns an unavailable estimate into
    zero: unresolved defaults stay uncapped.
    """
    rule = state.get("usage_cap_default")
    if state.get("usage_caps") or not isinstance(rule, dict):
        return
    from folith.application import task_setup
    from folith import usage_caps
    from . import adapter

    size = {}
    if panel is not None and str(getattr(panel, "_dirty_job", "") or "") == job_id:
        source_size = getattr(panel, "source_size", None)
        try:
            size = dict(source_size() or {}) if callable(source_size) else {}
        except Exception:  # noqa: BLE001 - fall back to the shared reader
            size = {}
    if not size:
        try:
            size = dict(adapter.source_size(job_id) or {})
        except Exception:  # noqa: BLE001 - unavailable estimate stays uncapped
            size = {}
    view = adapter.task_setup_view(window.config, job_id, state)
    strategy = dict(view.get("strategy") or {})
    estimate = {"calls": 0}
    try:
        estimate = adapter.strategy_estimate(
            strategy, int(size.get("segments") or 0),
            int(size.get("chars") or 0))
    except Exception:  # noqa: BLE001
        estimate = {"calls": 0}
    resolved = task_setup.resolve_usage_cap_default(
        rule, int(estimate.get("calls") or 0))
    if not resolved.get("max_calls"):
        return
    try:
        usage_caps.set_caps(job_id, max_calls=int(resolved["max_calls"]),
                            max_tokens=None)
    except Exception:  # noqa: BLE001 - do not block Start on the sidecar
        pass


def _dismiss_prepare_tip(window) -> None:
    marks = getattr(window, "_coach", None)
    if marks is not None and marks.showing() == "prepare":
        marks.close()


def _adopt_selected_precedents(window, job_id: str, panel, payload: dict) -> bool:
    """Adopt checked judgments before starting; failure is shown and stops start."""
    from . import adapter

    cards = getattr(panel, "precedent_cards", None) if panel is not None else None
    if cards is None or not callable(getattr(cards, "adopt_selected", None)):
        return True
    try:
        cards.adopt_selected(
            job_id, target_lang=str(payload.get("target_lang") or ""),
            source_lang=str(payload.get("source_lang") or ""))
    except adapter.AdapterError as exc:
        window._failure(i18n.tr('无法保存译前设置'), str(exc))
        return False
    except Exception as exc:  # noqa: BLE001 - keep the preparation page on failure
        window._failure(i18n.tr('无法保存译前设置'), f"{type(exc).__name__}: {exc}")
        return False
    return True


def apply_setup_and_dismiss_prepare_tip(window, job_id: str, setup: dict) -> None:
    """Apply the preparation payload and retire the prepare tip on start."""
    from . import adapter

    panel = getattr(getattr(window, "workbench", None), "setup_panel", None)
    if panel is not None and str(
            (getattr(panel, "_view", None) or {}).get("job_id") or "") == str(
                job_id):
        blocker = getattr(panel, "block_invalid_usage_cap", None)
        if callable(blocker) and blocker():
            return
    adapter.apply_task_setup(window.config, job_id, setup)
    cards = getattr(panel, "precedent_cards", None)
    if cards is not None and callable(getattr(cards, "adopt_selected", None)):
        cards.adopt_selected(
            job_id, target_lang=str(setup.get("target_lang") or ""),
            source_lang=str(setup.get("source_lang") or ""))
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
    blocker = getattr(panel, "block_invalid_usage_cap", None)
    if callable(blocker) and blocker():
        return False
    # The panel is filled from the task; applying an untouched payload
    # would replace import-declared delivery choices with panel defaults.
    # Persist only when the user actually edited a preparation field.
    payload = panel.payload()
    saved_project = str(pending_state.get("project_id") or "")
    picked_project = str(payload.get("project_id") or "")
    dirty = set(getattr(panel, "_dirty", None) or ())
    if not dirty and picked_project == saved_project:
        if not _adopt_selected_precedents(window, job_id, panel, payload):
            return False
        _persist_pending_usage_cap(window, job_id, pending_state, panel)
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
    current_state = adapter.load_state(job_id)
    if isinstance(current_state, dict):
        _persist_pending_usage_cap(window, job_id, current_state, panel)
    if not _adopt_selected_precedents(window, job_id, panel, payload):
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
