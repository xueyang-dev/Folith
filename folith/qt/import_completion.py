"""Post-refresh follow-up for a completed import (#834).

The home list is read by :meth:`MainWindow._refresh_home_async`; only after that
read lands may the batch result callback, partial-failure notice, selection and
open-new-task step run.  Keeping this here leaves the window's import callback
small and makes the required order explicit and testable.
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

from ..application.job_config import (
    GUI_DEFERRED_TABULAR_SUFFIXES,
    GUI_SOURCE_SUFFIXES,
)
from . import i18n, xliff_io
from .outline_loader import outline_loader


def _list_sep() -> str:
    return "、" if i18n.language().startswith("zh") else ", "


def deferred_tabular_notice() -> str:
    """Localized refusal message shared by every desktop GUI import entry point."""
    return i18n.tr(
        "图形界面暂不支持导入表格与键值文件（.csv、.tsv、.json、.po、.rpy、.yaml、.yml、.xlsx），"
        "请改用命令行处理（folith run）。"
    )


def format_mixed_deferred_notice(
    *,
    created_count: int,
    created_names: Sequence[str],
    deferred_names: Sequence[str],
) -> str:
    """Single combined notice when a selection mixes supported docs and deferred tabular files."""
    sep = _list_sep()
    created_text = sep.join(str(name) for name in list(created_names)[:3])
    deferred_list = [str(name) for name in deferred_names]
    skipped_text = sep.join(deferred_list[:3])
    if len(deferred_list) > 3:
        skipped_text += i18n.tr(" 等 {v0} 个", v0=len(deferred_list))
    return i18n.tr(
        "已创建 {v0} 个新任务（{v1}）；未导入 {v2}：{v3}",
        v0=int(created_count),
        v1=created_text,
        v2=skipped_text,
        v3=deferred_tabular_notice(),
    )


def _is_gui_importable(path: str) -> bool:
    suffix = Path(path).suffix.lower()
    return suffix in GUI_SOURCE_SUFFIXES or suffix in xliff_io.BILINGUAL_SUFFIXES


def refuse_deferred_tabular_paths(window, paths: list[str]) -> list[str]:
    """Filter out GUI-deferred tabular/KV paths and emit or stage one unified notice."""
    kept: list[str] = []
    deferred_names: list[str] = []
    for item in paths or ():
        if Path(item).suffix.lower() in GUI_DEFERRED_TABULAR_SUFFIXES:
            deferred_names.append(Path(item).name)
        else:
            kept.append(item)
    if not deferred_names:
        return kept
    if any(_is_gui_importable(item) for item in kept):
        existing = list(getattr(window, "_pending_deferred_tabular_names", None) or ())
        for name in deferred_names:
            if name not in existing:
                existing.append(name)
        window._pending_deferred_tabular_names = existing
    else:
        window._pending_deferred_tabular_names = []
        window._notice(deferred_tabular_notice(), error=True, task=False)
    return kept


def _consume_pending_deferred_names(window) -> list[str]:
    names: list[str] = []
    for src in (
        getattr(window, "_pending_deferred_tabular_names", None) or (),
        getattr(getattr(window, "home", None), "_dropped_deferred_tabular", None) or (),
    ):
        for item in src:
            text = str(item)
            if text and text not in names:
                names.append(text)
    window._pending_deferred_tabular_names = []
    home = getattr(window, "home", None)
    if home is not None and hasattr(home, "_dropped_deferred_tabular"):
        home._dropped_deferred_tabular = []
    return names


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
    deferred_names = _consume_pending_deferred_names(window)
    if on_result is not None:
        on_result(results)
    if failed and on_result is None:
        window._failure(i18n.tr('部分文档未导入'),
                        "；".join(f"{item.filename}：{item.error}"
                                  for item in failed), task=False)
    if results:
        window.home.select_job(results[0].job_id)
        if deferred_names:
            window._notice(
                format_mixed_deferred_notice(
                    created_count=len(created),
                    created_names=[item.filename for item in results[:3]],
                    deferred_names=deferred_names,
                ),
                error=True,
                task=False,
            )
        else:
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
    elif deferred_names:
        window._notice(deferred_tabular_notice(), error=True, task=False)
    timing.flush()
