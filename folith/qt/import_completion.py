"""Post-refresh follow-up for a completed import (#834, #1098).

The home list is read by :meth:`MainWindow._refresh_home_async`; only after that
read lands may the batch result callback, partial-failure notice, selection and
open-new-task step run.  Every import batch carries its own immutable
``deferred_names`` tuple end-to-end through its callbacks (never stored on the
window or library view) so mixed bilingual, failed, cancelled, or back-to-back
imports never drop or cross-contaminate deferred tabular notices.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Sequence

from ..application.job_config import GUI_DEFERRED_TABULAR_SUFFIXES
from . import i18n
from .outline_loader import outline_loader


def _list_sep() -> str:
    return "、" if i18n.language().startswith("zh") else ", "


def _clause_sep() -> str:
    return "；" if i18n.language().startswith("zh") else "; "


def deferred_tabular_notice() -> str:
    """Localized refusal message shared by every desktop GUI import entry point."""
    return i18n.tr(
        "图形界面暂不支持导入表格与键值文件（.csv、.tsv、.json、.po、.rpy、.yaml、.yml、.xlsx），"
        "请改用命令行处理（folith run）。"
    )


def format_deferred_names(deferred_names: Sequence[str]) -> str:
    """Format up to 3 deferred tabular filenames with a localized overflow suffix."""
    deferred_list = [str(name) for name in deferred_names if str(name)]
    skipped_text = _list_sep().join(deferred_list[:3])
    if len(deferred_list) > 3:
        skipped_text += i18n.tr(" 等 {v0} 个", v0=len(deferred_list))
    return skipped_text


def format_deferred_only_notice(deferred_names: Sequence[str]) -> str:
    """Refusal notice naming specific deferred tabular files alongside the shared reason."""
    skipped_text = format_deferred_names(deferred_names)
    if not skipped_text:
        return deferred_tabular_notice()
    return i18n.tr(
        "未导入 {v0}：{v1}",
        v0=skipped_text,
        v1=deferred_tabular_notice(),
    )


def append_deferred_suffix(base_message: str, deferred_names: Sequence[str]) -> str:
    """Append the deferred tabular refusal clause to *base_message* when *deferred_names* is non-empty."""
    if not deferred_names:
        return base_message
    tail = format_deferred_only_notice(deferred_names)
    if not base_message:
        return tail
    sep = _clause_sep()
    clean_base = base_message.rstrip("。") if sep == "；" else base_message.rstrip(".")
    return f"{clean_base}{sep}{tail}"


def format_mixed_deferred_notice(
    *,
    created_count: int,
    created_names: Sequence[str],
    deferred_names: Sequence[str],
) -> str:
    """Single combined notice when a selection mixes supported docs and deferred tabular files."""
    created_text = _list_sep().join(str(name) for name in list(created_names)[:3])
    skipped_text = format_deferred_names(deferred_names)
    return i18n.tr(
        "已创建 {v0} 个新任务（{v1}）；未导入 {v2}：{v3}",
        v0=int(created_count),
        v1=created_text,
        v2=skipped_text,
        v3=deferred_tabular_notice(),
    )


def partition_deferred_tabular(paths: Sequence[str] | None) -> tuple[list[str], tuple[str, ...]]:
    """Purely split *paths* into ``(kept_paths, deferred_names)`` without mutating window state."""
    kept: list[str] = []
    deferred: list[str] = []
    for item in paths or ():
        if Path(item).suffix.lower() in GUI_DEFERRED_TABULAR_SUFFIXES:
            name = Path(item).name
            if name not in deferred:
                deferred.append(name)
        else:
            kept.append(item)
    return kept, tuple(deferred)


def prepare_import_batch(
    window,
    paths: Sequence[str] | None,
    extra_deferred: Sequence[str] = (),
) -> tuple[list[str], tuple[str, ...]]:
    """Partition an import batch's paths and emit the unified notice immediately if tabular-only."""
    kept, batch_deferred = partition_deferred_tabular(paths)
    merged: list[str] = []
    for name in (*extra_deferred, *batch_deferred):
        text = str(name)
        if text and text not in merged:
            merged.append(text)
    deferred_tuple = tuple(merged)
    if not kept and deferred_tuple:
        window._notice(deferred_tabular_notice(), error=True, task=False)
    return kept, deferred_tuple


def partition_external_files(
    window,
    paths: Sequence[str] | None,
    supported_suffixes: Sequence[str],
) -> tuple[list[str], tuple[str, ...]]:
    """Classify Finder/external open paths without staging deferred names on the window."""
    kept, deferred_names = partition_deferred_tabular(paths)
    supported: list[str] = []
    refused: list[str] = []
    for item in kept:
        if str(item).lower().endswith(tuple(supported_suffixes)):
            supported.append(item)
        else:
            refused.append(item)
    if not supported:
        if refused:
            msg = i18n.tr(
                "不支持的文件类型：{v0}；支持 {v1}。",
                v0="、".join(Path(item).name for item in refused),
                v1="、".join(supported_suffixes),
            )
            window._notice(append_deferred_suffix(msg, deferred_names), error=True, task=False)
        elif deferred_names:
            window._notice(deferred_tabular_notice(), error=True, task=False)
        return [], ()
    if refused:
        window._notice(
            i18n.tr(
                "不支持的文件类型：{v0}；支持 {v1}。",
                v0="、".join(Path(item).name for item in refused),
                v1="、".join(supported_suffixes),
            ),
            error=True,
            task=False,
        )
    return supported, deferred_names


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


def start_import_completion(
    window,
    results,
    *,
    timing,
    decision: bool,
    open_result: bool,
    on_result=None,
    deferred_names: Sequence[str] = (),
) -> None:
    """Attach the latest import completion to the next home read, then read.

    A newer import overwrites the pending callback (latest wins).  Stale reads
    only drop their rows and never start another read, so two imports cannot
    supersede each other forever.
    """
    batch_deferred = tuple(deferred_names)

    def after_refresh() -> None:
        after_import_refresh(
            window,
            results,
            timing=timing,
            decision=decision,
            open_result=open_result,
            on_result=on_result,
            deferred_names=batch_deferred,
        )

    window._pending_import_completion = after_refresh
    try:
        with timing.phase("refresh_home_submit"):
            window._refresh_home_async()
    except Exception as exc:  # noqa: BLE001 - refresh failure must not lose the import result
        window.home.set_status(i18n.tr("读取任务列表失败：{v0}", v0=exc))
        flush_pending(window)


def after_import_refresh(
    window,
    results,
    *,
    timing,
    decision: bool,
    open_result: bool,
    on_result=None,
    deferred_names: Sequence[str] = (),
) -> None:
    """Run the user-visible import follow-up in its historical order."""
    ok_results = [item for item in results if item.ok]
    created = [item for item in results if item.created]
    failed = [item for item in results if not item.ok]
    batch_deferred = tuple(deferred_names)
    if on_result is not None:
        on_result(results)
    if failed and on_result is None:
        fail_msg = "；".join(f"{item.filename}：{item.error}" for item in failed)
        if not ok_results and batch_deferred:
            fail_msg = append_deferred_suffix(fail_msg, batch_deferred)
        window._failure(i18n.tr("部分文档未导入"), fail_msg, task=False)
    if ok_results:
        window.home.select_job(ok_results[0].job_id)
        if batch_deferred:
            window._notice(
                format_mixed_deferred_notice(
                    created_count=len(created),
                    created_names=[item.filename for item in ok_results[:3]],
                    deferred_names=batch_deferred,
                ),
                error=True,
                task=False,
            )
        else:
            names = "、".join(item.filename for item in ok_results[:3])
            window._notice(
                i18n.tr("已创建 {v0} 个新任务（{v1}）", v0=len(created), v1=names),
                task=False,
            )
        # 已经在看这个任务时不要重复 open_job：完成回调是异步的，重复载入会把
        # 工作台已有的选择与编辑器内容再重置一次。
        if open_result and window._current_job_id != ok_results[0].job_id:
            with timing.phase("open_job"):
                window.open_job(
                    ok_results[0].job_id,
                    after_open=window.start_or_resume if decision else None,
                )
        elif decision:
            window.start_or_resume()
    elif batch_deferred:
        if failed and on_result is not None:
            fail_msg = "；".join(f"{item.filename}：{item.error}" for item in failed)
            window._notice(append_deferred_suffix(fail_msg, batch_deferred), error=True, task=False)
        elif not failed:
            window._notice(format_deferred_only_notice(batch_deferred), error=True, task=False)
    timing.flush()


def handle_import_failure(
    window,
    paths: Sequence[str],
    message: str,
    detail: str,
    *,
    on_result=None,
    deferred_names: Sequence[str] = (),
) -> None:
    """Report a document import worker failure while carrying this batch's deferred tabular names."""
    batch_deferred = tuple(deferred_names)
    if on_result is not None:
        on_result([SimpleNamespace(filename=Path(path).name, ok=False, error=message) for path in paths])
        if batch_deferred:
            fail_msg = "；".join(f"{Path(path).name}：{message}" for path in paths)
            window._notice(append_deferred_suffix(fail_msg, batch_deferred), error=True, task=False)
    else:
        window._failure(
            i18n.tr("导入失败"),
            append_deferred_suffix(message, batch_deferred),
            detail,
            task=False,
        )


def finish_bilingual_import(
    window,
    outcomes,
    *,
    open_result: bool,
    on_result=None,
    deferred_names: Sequence[str] = (),
) -> None:
    """Complete a bilingual (XLIFF) import batch and include any deferred tabular filenames."""
    batch_deferred = tuple(deferred_names)
    successful = [item["result"] for item in outcomes if item.get("result")]
    failed = [item for item in outcomes if item.get("error")]
    window.refresh_home()
    if on_result is not None:
        on_result([
            SimpleNamespace(
                filename=(item.get("result") or {}).get("filename") or Path(item.get("path") or "").name,
                ok=bool(item.get("result")),
                error=item.get("error", ""),
            )
            for item in outcomes
        ])
    if failed and on_result is None:
        fail_msg = "\n".join(i18n.tr_dynamic(item["error"]) for item in failed)
        if not successful and batch_deferred:
            fail_msg = append_deferred_suffix(fail_msg, batch_deferred)
        window._failure(i18n.tr("部分双语文件未导入"), fail_msg, task=False)
    if successful:
        rejected = [
            item
            for result in successful
            for item in (result.get("report") or {}).get("rejections", [])
        ]
        warnings = [
            str(item)
            for result in successful
            for item in (result.get("report") or {}).get("warnings", [])
        ]
        excluded = sum(len(result.get("excluded") or []) for result in successful)
        notice = i18n.tr("已导入 {v0} 个双语文件。", v0=len(successful))
        if excluded:
            notice += " " + i18n.tr(
                "另有 {v0} 个单元按「不翻译」排除，不会进入工作台。",
                v0=excluded,
            )
        notice = append_deferred_suffix(notice, batch_deferred)
        window._notice(notice, error=bool(batch_deferred), task=False)
        if rejected or warnings:
            details = "\n".join(
                [
                    f"{item.get('unit_ref', '')}: {i18n.tr_dynamic(item.get('reason', ''))}"
                    for item in rejected
                ]
                + [i18n.tr_dynamic(item) for item in warnings]
            )
            window._failure(
                i18n.tr("部分双语单元未导入") if rejected else i18n.tr("双语文件导入有提示"),
                details,
                task=False,
            )
        if open_result:
            window.open_job(successful[0]["job_id"])
    elif batch_deferred:
        if failed and on_result is not None:
            fail_msg = "；".join(
                f"{Path(item.get('path') or '').name}：{i18n.tr_dynamic(item['error'])}"
                for item in failed
            )
            window._notice(append_deferred_suffix(fail_msg, batch_deferred), error=True, task=False)
        elif not failed:
            window._notice(format_deferred_only_notice(batch_deferred), error=True, task=False)


def handle_bilingual_failure(
    window,
    paths: Sequence[str],
    message: str,
    detail: str,
    *,
    on_result=None,
    deferred_names: Sequence[str] = (),
) -> None:
    """Report a bilingual import worker failure while carrying this batch's deferred tabular names."""
    batch_deferred = tuple(deferred_names)
    if on_result is not None:
        on_result([SimpleNamespace(filename=Path(path).name, ok=False, error=message) for path in paths])
        if batch_deferred:
            fail_msg = "；".join(f"{Path(path).name}：{message}" for path in paths)
            window._notice(append_deferred_suffix(fail_msg, batch_deferred), error=True, task=False)
    else:
        window._failure(
            i18n.tr("双语文件导入失败"),
            append_deferred_suffix(i18n.tr_dynamic(message), batch_deferred),
            detail,
            task=False,
        )
