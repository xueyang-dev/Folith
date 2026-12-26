"""Post-refresh follow-up for a completed import (#834).

The home list is read by :meth:`MainWindow._refresh_home_async`; only after that
read lands may the batch result callback, partial-failure notice, selection and
open-new-task step run.  Keeping this here leaves the window's import callback
small and makes the required order explicit and testable.
"""
from __future__ import annotations

from pathlib import Path

from ..application.job_config import (
    GUI_DEFERRED_TABULAR_MESSAGE,
    GUI_DEFERRED_TABULAR_SUFFIXES,
)
from . import i18n
from .outline_loader import outline_loader


def refuse_deferred_tabular_paths(window, paths: list[str]) -> list[str]:
    """Filter out GUI-deferred tabular/KV paths and emit one unified notice when any are present."""
    kept: list[str] = []
    deferred: list[str] = []
    for item in paths or ():
        if Path(item).suffix.lower() in GUI_DEFERRED_TABULAR_SUFFIXES:
            deferred.append(item)
        else:
            kept.append(item)
    if deferred:
        window._notice(GUI_DEFERRED_TABULAR_MESSAGE, error=True, task=False)
    return kept


def invalidate_reimports(results) -> None:
    """Drop old outline caches before the async library read is requested."""
    for item in results:
        if item.ok and not item.created:
            outline_loader().invalidate(item.job_id)


def flush_pending(window) -> None:
    """Run the latest import completion once, if one is waiting on a read."""
    callback = getattr(window, "_pending_import_completion", None)
    if callback is None:
        return
    window._pending_import_completion = None
    callback()


def start_import_completion(window, results, *, timing, decision: bool,
                            open_result: bool, on_result=None) -> None:
    """Attach the latest import completion to the next home read, then read.

    A newer import overwrites the pending callback (latest wins).  Stale reads
    only drop their rows and never start another read, so two imports cannot
    supersede each other forever.
    """
    def after_refresh() -> None:
        after_import_refresh(
            window, results, timing=timing, decision=decision,
            open_result=open_result, on_result=on_result)

    window._pending_import_completion = after_refresh
    try:
        with timing.phase("refresh_home_submit"):
            window._refresh_home_async()
    except Exception as exc:  # noqa: BLE001 - refresh failure must not lose the import result
        window.home.set_status(i18n.tr('读取任务列表失败：{v0}', v0=exc))
        flush_pending(window)


def after_import_refresh(window, results, *, timing, decision: bool,
                         open_result: bool, on_result=None) -> None:
    """Run the user-visible import follow-up in its historical order."""
    created = [item for item in results if item.created]
    failed = [item for item in results if not item.ok]
    if on_result is not None:
        on_result(results)
    if failed and on_result is None:
        window._failure(i18n.tr('部分文档未导入'),
                        "；".join(f"{item.filename}：{item.error}"
                                  for item in failed), task=False)
    if results:
        window.home.select_job(results[0].job_id)
        names = "、".join(item.filename for item in results[:3])
        window._notice(i18n.tr('已创建 {v0} 个新任务（{v1}）',
                               v0=len(created), v1=names), task=False)
        # 已经在看这个任务时不要重复 open_job：完成回调是异步的，重复载入会把
        # 工作台已有的选择与编辑器内容再重置一次。
        if open_result and window._current_job_id != results[0].job_id:
            with timing.phase("open_job"):
                window.open_job(
                    results[0].job_id,
                    after_open=window.start_or_resume if decision else None)
        elif decision:
            window.start_or_resume()
    timing.flush()
