"""Synchronous home-library refresh and its import-completion hand-off (#834).

A synchronous refresh bumps the home-list generation so any older asynchronous
read is ignored.  Because it supersedes that read, it must also flush an import
completion that was waiting on it; otherwise the completion callback is orphaned
forever and the batch result never reaches the caller.
"""
from __future__ import annotations

from . import adapter, i18n, import_completion


def refresh_now(window) -> None:
    window._home_generation = getattr(window, "_home_generation", 0) + 1
    try:
        rows = adapter.list_jobs()
        projects = adapter.project_options()
    except Exception as exc:  # noqa: BLE001 - the list must still render
        window.home.set_status(i18n.tr('读取任务列表失败：{v0}', v0=exc))
    else:
        window.home.set_projects(projects)
        window.home.set_rows(rows)
        # 脚注不再重复"共 N 个任务"（指标条已经报了数）：留空 → 脚注显示选中摘要。
        window.home.set_status("")
    finally:
        import_completion.flush_pending(window)
