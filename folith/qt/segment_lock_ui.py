"""Qt affordances for explicit segment lock/unlock (#151 AC3).

The workbench owns the editing surface, but the lock policy lives in
:mod:`folith.segment_locks`.  This module is the only place that turns that
policy into a menu entry, a confirmation dialog and user-facing notices.
"""
from __future__ import annotations

from folith import segment_locks
from . import adapter, i18n, prompts


def install(view) -> None:
    """Add the lock/unlock entry to the workbench's existing 「更多」 menu."""
    menu = view.segment_more_button.menu()
    menu.addSeparator()
    action = menu.addAction(i18n.tr('锁定本段'))
    action.triggered.connect(
        lambda _checked=False: view.lockRequested.emit(int(view._current_index)))
    view._segment_lock_action = action


def sync_action(view, row) -> None:
    """Keep the entry's wording and enabled state in step with the selected row."""
    action = getattr(view, "_segment_lock_action", None)
    if action is None:
        return
    pairs = view._state.get("pairs") or []
    pair = (pairs[row.index] if 0 <= row.index < len(pairs)
            and isinstance(pairs[row.index], dict) else {})
    enabled = not row.excluded and bool(pair)
    if segment_locks.unlockable(pair):
        action.setText(i18n.tr('解锁本段…'))
        action.setToolTip(i18n.tr(
            '解除这一段的锁定以便修改；原始双语文件中的锁定属性不会被改写'))
        action.setEnabled(enabled)
    elif segment_locks.is_locked(pair):
        action.setText(i18n.tr('本段只读（不可解锁）'))
        action.setToolTip(i18n.tr('这一段的只读原因不是锁定，不能在任务里解除'))
        action.setEnabled(False)
    else:
        action.setText(i18n.tr('锁定本段'))
        action.setToolTip(i18n.tr('锁定后本段只读，直到你再次解锁'))
        action.setEnabled(enabled)


def unlock_message(index: int, pair) -> str:
    number = int(index) + 1
    if segment_locks.imported_locked(pair):
        return i18n.tr(
            '第 {v0} 段在原 CAT 工具（XLIFF / SDLXLIFF / MQXLIFF）中是锁定的。'
            '解锁后可以在本任务里修改；导出时会保留原文件的锁定属性，'
            '并提示被修改的锁定段。', v0=number)
    return i18n.tr(
        '第 {v0} 段是你锁定的。解锁后可以修改，之后可以再锁定。',
        v0=number)


def unlock_confirmation(parent, index: int, pair) -> prompts.ConfirmDialog:
    """Build the explicit confirmation; danger tone puts the default on Cancel."""
    return prompts.ConfirmDialog(
        parent, i18n.tr('解锁段落'), unlock_message(index, pair),
        yes=i18n.tr('解锁'), no=i18n.tr('取消'), tone="danger")


def toggle_lock(window, index: int) -> None:
    """Confirm when unlocking, persist through the lock policy, then refresh."""
    job_id = getattr(window, "_current_job_id", "")
    if not job_id:
        return
    try:
        state = adapter.load_state(job_id)
        pairs = state.get("pairs") or []
        pair = pairs[int(index)] if 0 <= int(index) < len(pairs) else {}
        if not isinstance(pair, dict):
            return
        number = int(index) + 1
        if segment_locks.is_locked(pair):
            if not segment_locks.unlockable(pair):
                window._notice(i18n.tr(
                    '这一段的只读原因不是锁定，不能在任务里解除'),
                    error=True, job_id=job_id)
                return
            if not window._confirm(
                    i18n.tr('解锁段落'), unlock_message(index, pair),
                    yes=i18n.tr('解锁'), no=i18n.tr('取消'), tone="danger"):
                return
            segment_locks.unlock_segment(job_id, index)
            message = i18n.tr('已解锁第 {v0} 段；现在可以修改。', v0=number)
        else:
            segment_locks.lock_segment(job_id, index)
            message = i18n.tr('已锁定第 {v0} 段。', v0=number)
    except (RuntimeError, ValueError, IndexError) as exc:
        window._failure(i18n.tr('无法更改段落锁定'), str(exc), job_id=job_id)
        return
    window._notice(message, job_id=job_id)
    window.refresh_workbench(force=True)
    window.workbench.reload_current_segment(force=True)


def _with_modified_count(message: str, result) -> str:
    count = int((result or {}).get("modified_locked_count") or 0)
    if not count:
        return message
    return f"{message} {i18n.tr('{v0} 个原锁定段被修改。', v0=count)}"


def export_notice(result) -> str:
    return _with_modified_count(i18n.tr('双语文件已导出。'), result)


def generated_export_notice(result) -> str:
    units = int((result or {}).get("units") or 0)
    return _with_modified_count(
        i18n.tr('已导出 XLIFF 1.2（{v0} 段）。', v0=units), result)
