"""Post-refresh follow-up for a completed import (#834).

The home list is read by :meth:`MainWindow._refresh_home_async`; only after that
read lands may the batch result callback, partial-failure notice, selection and
open-new-task step run.  Keeping this here leaves the window's import callback
small and makes the required order explicit and testable.
"""
from __future__ import annotations

from . import i18n
from .outline_loader import outline_loader


def after_import_refresh(window, results, *, timing, decision: bool,
                         open_result: bool, on_result=None) -> None:
    """Run the user-visible import follow-up in its historical order."""
    created = [item for item in results if item.created]
    failed = [item for item in results if not item.ok]
    # A re-import replaces the source bytes and deletes the sidecar
    # (commands.import_document).  Drop the old cached outline so the next
    # open_job triggers a fresh parse instead of returning stale data.
    for item in results:
        if item.ok and not item.created:
            outline_loader().invalidate(item.job_id)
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
