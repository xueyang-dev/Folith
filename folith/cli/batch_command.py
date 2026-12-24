"""``folith batch`` command routing, schema and human output.

The command is a thin application-layer wrapper: it never imports core or Qt
and never sends model requests.  Registration follows A1's one-line table in
``folith.cli.registry``.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import sys
from typing import Any, Optional

_STR = {"type": "string"}
_STR_NULL = {"type": ["string", "null"]}
_INT = {"type": "integer"}
_INT_NULL = {"type": ["integer", "null"]}
_BOOL = {"type": "boolean"}

_PLAN_RESULT_ITEM_SCHEMA = {
    "type": "object",
    "required": ["path", "name", "status", "status_label", "action",
                 "output_dir", "estimated_usage"],
    "properties": {
        "path": {"type": "string"},
        "source": {"type": "string"},
        "relative_path": {"type": "string"},
        "name": {"type": "string"},
        "filename": {"type": "string"},
        "stem": {"type": "string"},
        "status": {"type": "string"},
        "status_label": {"type": "string"},
        "action": {"type": "string"},
        "reason": {"type": "string"},
        "job_id": {"type": ["string", "null"]},
        "project_id": {"type": ["string", "null"]},
        "output_dir": {"type": ["string", "null"]},
        "output": {"type": ["string", "null"]},
        "output_subdir": {"type": ["string", "null"]},
        "will_call_model": {"type": "boolean"},
        "estimated_usage": {
            "type": "object",
            "required": ["segment_count", "estimated_calls", "estimated_tokens"],
            "properties": {
                "segment_count": {"type": ["integer", "null"]},
                "estimated_calls": {"type": ["integer", "null"]},
                "estimated_tokens": {"type": ["integer", "null"]},
            },
        },
        "plan": {"type": ["object", "null"]},
        "resolution": {"type": ["object", "null"]},
        "duplicate_of": {"type": ["string", "null"]},
        "content_sha256": {"type": ["string", "null"]},
        "note": {"type": "string"},
    },
}

_RUN_RESULT_ITEM_SCHEMA = {
    "type": "object",
    "required": ["path", "name", "status", "status_label", "action",
                 "job_id", "output_dir", "attempts", "error",
                 "missing_review_segments", "review_hint"],
    "properties": {
        "path": _STR,
        "source": _STR,
        "relative_path": _STR,
        "name": _STR,
        "filename": _STR,
        "stem": _STR,
        "job_id": _STR_NULL,
        "project_id": _STR_NULL,
        "action": _STR,
        "planned_status": _STR,
        "status": {
            "type": "string",
            "enum": ["pending", "running", "completed", "failed", "needs_human"],
        },
        "status_label": _STR,
        "output_dir": _STR_NULL,
        "output_subdir": _STR_NULL,
        "duplicate_of": _STR_NULL,
        "content_sha256": _STR_NULL,
        "will_call_model": _BOOL,
        "note": _STR,
        "reason": _STR,
        "attempts": _INT,
        "started_at": _STR_NULL,
        "finished_at": _STR_NULL,
        "error": {
            "type": ["object", "null"],
            "properties": {"code": _STR, "message": _STR, "hint": _STR},
        },
        "task_status": _STR,
        "task_status_label": _STR,
        "blocking_count": _INT,
        "can_deliver": _BOOL,
        "missing_review_segments": _INT_NULL,
        "review_hint": _STR,
        "deferred_reason": _STR,
        "exported_files": {"type": "array", "items": {"type": "object"}},
        "export_output_dir": _STR,
        "usage_baseline": {"type": ["object", "null"]},
        "original_caps": {"type": ["object", "null"]},
        "caps_applied": _BOOL,
        "caps_restore_pending": _BOOL,
        "caps_written": {"type": ["object", "null"]},
    },
}

_CAPS_SCHEMA = {
    "type": "object",
    "required": ["max_calls", "max_tokens"],
    "properties": {"max_calls": _INT_NULL, "max_tokens": _INT_NULL},
}

_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "action"],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "command": {"type": "string", "const": "batch"},
        "data_dir": {"type": ["string", "null"]},
        "action": {
            "type": "string",
            "enum": ["plan", "run", "resume", "retry", "status"],
        },
        "dry_run": {"type": "boolean"},
        "requests_sent": {"type": "integer"},
        "target_lang": _STR,
        "preset": _STR,
        "source_lang": _STR,
        "style": _STR,
        "project_id": _STR_NULL,
        "connection": _STR,
        "provider": _STR,
        "model": _STR,
        "base_url": _STR,
        "online": _BOOL,
        "privacy_mode": _BOOL,
        "privacy_blocked": _BOOL,
        "output_root": _STR,
        "output": _STR,
        "files": {"type": "array", "items": _PLAN_RESULT_ITEM_SCHEMA},
        "jobs": {"type": "array", "items": {"type": "object"}},
        "counts": {
            "type": "object",
            "required": ["total"],
            "properties": {
                "total": _INT,
                "new": _INT,
                "continue": _INT,
                "completed": _INT,
                "bad": _INT,
                "conflict": _INT,
                "unique_jobs": _INT,
                "duplicate_files": _INT,
                "failed": _INT,
                "needs_human": _INT,
                "pending": _INT,
                "running": _INT,
            },
        },
        "estimated_usage": {
            "type": "object",
            "required": ["segment_count", "estimated_calls", "estimated_tokens"],
            "properties": {
                "segment_count": _INT,
                "estimated_calls": _INT,
                "estimated_tokens": _INT,
            },
        },
        "segment_count": _INT,
        "estimated_calls": _INT,
        "estimated_tokens": _INT,
        "same_name_groups": {"type": "array", "items": {"type": "object"}},
        "duplicate_content_groups": {"type": "array", "items": {"type": "object"}},
        "batch_id": _STR,
        "created_at": _STR,
        "updated_at": _STR,
        "status": _STR,
        "status_label": _STR,
        "exit_code": _INT,
        "stop_reason": _STR,
        "config": {"type": "object"},
        "caps": _CAPS_SCHEMA,
        "batch_caps": _CAPS_SCHEMA,
        "used": {
            "type": "object",
            "required": ["calls", "tokens"],
            "properties": {"calls": _INT, "tokens": _INT},
        },
        "cap_reached": {
            "type": "object",
            "required": ["calls", "tokens"],
            "properties": {"calls": _BOOL, "tokens": _BOOL},
        },
        "items": {"type": "array", "items": _RUN_RESULT_ITEM_SCHEMA},
        "missing_review_segments": _INT,
        "review_hint": _STR,
        "batches": {"type": "array", "items": {"type": "object"}},
        "count": _INT,
    },
}

COMMAND = {
    "summary": "批量预览与执行：plan 预览；run/resume/retry/status 顺序执行、续跑、"
               "只重试失败项、查看批次状态或列表；支持单本上限与整批上限；不发并行请求",
    "arguments": [
        {"name": "action", "type": "string", "required": True,
         "description": "操作：plan（只预览）/ run（执行）/ resume（续跑）/ "
                        "retry（只重试失败项）/ status（查看批次）"},
        {"name": "PATH", "type": "string", "required": False,
         "description": "plan/run：文件夹或文件路径（可传多个）；"
                        "resume/retry/status：批次编号（status 省略时列出已有批次）"},
        {"name": "--target", "type": "string", "required": False,
         "description": "目标语言（默认简体中文）"},
        {"name": "--output", "type": "string", "required": False,
         "description": "plan/run 必填：批次输出根目录；每个文件各自使用一个子文件夹（预览不会创建目录）"},
        {"name": "--preset", "type": "string", "required": False,
         "description": "翻译预设：fast / standard / precise（默认 standard）"},
        {"name": "--source", "type": "string", "required": False,
         "description": "原文语言（如 English / 简体中文；省略时逐文件判断）"},
        {"name": "--style", "type": "string", "required": False,
         "description": "预设风格：academic / technical / professional / literary / legal / publicity / general"},
        {"name": "--project", "type": "string", "required": False,
         "description": "项目 ID"},
        {"name": "--connection", "type": "string", "required": False,
         "description": "覆盖翻译角色的已保存连接（名称或 ID）"},
        {"name": "--reviewer-connection", "type": "string", "required": False,
         "description": "覆盖审校角色的已保存连接（名称或 ID）"},
        {"name": "--auxiliary-connection", "type": "string", "required": False,
         "description": "覆盖辅助角色的已保存连接（名称或 ID）"},
        {"name": "--vision-connection", "type": "string", "required": False,
         "description": "覆盖视觉/OCR 角色的已保存连接（名称或 ID）"},
        {"name": "--max-calls", "type": "string", "required": False,
         "description": "单本上限：每本书最多调用模型的次数（正整数；到上限暂停，可续跑）"},
        {"name": "--max-tokens", "type": "string", "required": False,
         "description": "单本上限：每本书最多使用的 token 数（正整数；到上限暂停，可续跑）"},
        {"name": "--max-usd", "type": "string", "required": False,
         "description": "暂不支持按金额设上限（传入会以退出码 2 拒绝）"},
        {"name": "--batch-max-calls", "type": "string", "required": False,
         "description": "整批上限：整批累计最多调用模型的次数（正整数；到线后不再开新书）"},
        {"name": "--batch-max-tokens", "type": "string", "required": False,
         "description": "整批上限：整批累计最多使用的 token 数（正整数；到线后不再开新书）"},
        {"name": "--json", "type": "boolean", "required": False,
         "description": "输出单个 JSON 对象（stdout）；日志走 stderr"},
        {"name": "--data-dir", "type": "string", "required": False,
         "description": "覆盖数据目录（必须已存在且可用，不会悄悄换目录）"},
        {"name": "--events", "type": "string", "required": False,
         "description": "按 JSON Lines 向 stderr 写入进度事件（仅支持 jsonl；固定类型：started / stage / progress / waiting_human / usage / warning / finished）；stdout 仍只有单个最终 JSON 对象"},
    ],
    "result_schema": _RESULT_SCHEMA,
}


def add_arguments(child: argparse.ArgumentParser) -> None:
    child.add_argument("action", metavar="ACTION",
                       choices=("plan", "run", "resume", "retry", "status"),
                       help="操作：plan / run / resume / retry / status")
    child.add_argument("paths", metavar="PATH", nargs="*",
                       help="plan/run：文件夹或文件路径（可多个）；resume/retry/status：批次编号")
    child.add_argument("--target", default=None, help="目标语言")
    child.add_argument("--output", default=None, help="批次输出根目录（plan/run 必填）")
    child.add_argument("--preset", choices=("fast", "standard", "precise"),
                       default="standard", help="翻译预设（默认 standard）")
    child.add_argument("--source", dest="source_lang", default=None,
                       help="原文语言（省略时逐文件判断）")
    child.add_argument("--style", default=None,
                       help="预设风格：academic / technical / professional / "
                            "literary / legal / publicity / general；省略用默认风格")
    child.add_argument("--project", default=None, help="项目 ID")
    child.add_argument("--connection", default=None,
                       help="覆盖翻译角色的已保存连接（名称或 ID）")
    child.add_argument("--reviewer-connection", dest="reviewer_connection", default=None,
                       help="覆盖审校角色的已保存连接（名称或 ID）")
    child.add_argument("--auxiliary-connection", dest="auxiliary_connection", default=None,
                       help="覆盖辅助角色的已保存连接（名称或 ID）")
    child.add_argument("--vision-connection", "--ocr-connection",
                       dest="vision_connection", default=None,
                       help="覆盖视觉/OCR 角色的已保存连接（名称或 ID）")
    child.add_argument("--max-calls", dest="max_calls", default=None,
                       help="单本上限：每本书最多调用模型的次数（正整数）")
    child.add_argument("--max-tokens", dest="max_tokens", default=None,
                       help="单本上限：每本书最多使用的 token 数（正整数）")
    child.add_argument("--max-usd", dest="max_usd", default=None,
                       help="暂不支持按金额设上限（传入会以退出码 2 拒绝）")
    child.add_argument("--batch-max-calls", "--max-batch-calls",
                       dest="batch_max_calls", default=None,
                       help="整批上限：整批累计最多调用模型的次数（正整数）")
    child.add_argument("--batch-max-tokens", "--max-batch-tokens",
                       dest="batch_max_tokens", default=None,
                       help="整批上限：整批累计最多使用的 token 数（正整数）")


def _data_dir_hint(*, explicit: bool) -> str:
    if explicit:
        return ("请确认 --data-dir 指向已存在且可读写的目录；"
                "本命令不会创建或改写数据目录。")
    return "运行 folith init --json 创建默认数据目录后重试；本命令不会自动创建数据目录。"


def dispatch(ns: argparse.Namespace, json_mode: bool,
             events: Optional[Any] = None) -> int:
    from folith.application import batch  # noqa: PLC0415
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415
    from folith.application.inspection import (  # noqa: PLC0415
        DataDirUnusableError,
        resolve_data_dir,
    )
    from folith.cli import entry  # noqa: PLC0415

    explicit_data_dir = getattr(ns, "data_dir", None) is not None
    try:
        data_dir = resolve_data_dir(getattr(ns, "data_dir", None))
    except DataDirUnusableError as exc:
        if events is not None:
            events.error_code = "data_dir_unusable"
        return entry._emit_error(
            "data_dir_unusable", str(exc), json_mode=json_mode, command="batch",
            hint=_data_dir_hint(explicit=explicit_data_dir),
            next_command=("folith init --data-dir <目录> --json"
                          if explicit_data_dir else "folith init --json"))
    action = str(getattr(ns, "action", "") or "").strip()
    paths = [str(item) for item in (getattr(ns, "paths", None) or [])]

    def _on_batch_event(payload: Any) -> None:
        if events is not None:
            events.emit_event(dict(payload))

    def _on_batch_started(batch_id: str) -> None:
        if events is not None:
            events.emit_event({
                "type": "stage",
                "job_id": "",
                "batch_id": batch_id,
                "stage": "batch_started",
                "status": "running",
            })

    try:
        with contextlib.redirect_stdout(
                io.StringIO() if events is not None else sys.stderr):
            if action == "plan":
                payload = batch.plan_batch(
                    paths, data_dir,
                    target_lang=getattr(ns, "target", None),
                    output=getattr(ns, "output", None),
                    preset=str(getattr(ns, "preset", "standard") or "standard"),
                    project_id=getattr(ns, "project", None),
                    connection=getattr(ns, "connection", None),
                    source_lang=getattr(ns, "source_lang", None),
                    reviewer_connection=getattr(ns, "reviewer_connection", None),
                    auxiliary_connection=getattr(ns, "auxiliary_connection", None),
                    vision_connection=getattr(ns, "vision_connection", None),
                    style=getattr(ns, "style", None),
                )
            elif action == "run":
                payload = batch.run_batch(
                    paths, data_dir,
                    target_lang=getattr(ns, "target", None),
                    output=getattr(ns, "output", None),
                    preset=str(getattr(ns, "preset", "standard") or "standard"),
                    project_id=getattr(ns, "project", None),
                    connection=getattr(ns, "connection", None),
                    source_lang=getattr(ns, "source_lang", None),
                    reviewer_connection=getattr(ns, "reviewer_connection", None),
                    auxiliary_connection=getattr(ns, "auxiliary_connection", None),
                    vision_connection=getattr(ns, "vision_connection", None),
                    style=getattr(ns, "style", None),
                    max_calls=getattr(ns, "max_calls", None),
                    max_tokens=getattr(ns, "max_tokens", None),
                    max_usd=getattr(ns, "max_usd", None),
                    batch_max_calls=getattr(ns, "batch_max_calls", None),
                    batch_max_tokens=getattr(ns, "batch_max_tokens", None),
                    on_event=(_on_batch_event if events is not None else None),
                    on_batch_started=(
                        _on_batch_started if events is not None else None),
                )
            elif action in ("resume", "retry", "status"):
                ids = [item.strip() for item in paths if item.strip()]
                if action == "status":
                    if len(ids) > 1:
                        raise batch._fail(
                            "invalid_arguments",
                            "batch status 最多接受一个批次编号；省略编号可列出已有批次。",
                            hint="用法：folith batch status [批次编号] --json",
                            exit_code=2)
                    if not ids:
                        payload = batch.list_batches(data_dir)
                    else:
                        payload = batch.status_batch(ids[0], data_dir)
                elif len(ids) != 1:
                    raise batch._fail(
                        "invalid_arguments",
                        f"batch {action} 需要且只接受一个批次编号。",
                        hint=f"用法：folith batch {action} <批次编号> --json",
                        exit_code=2)
                elif action == "resume":
                    payload = batch.resume_batch(
                        ids[0], data_dir,
                        max_calls=getattr(ns, "max_calls", None),
                        max_tokens=getattr(ns, "max_tokens", None),
                        max_usd=getattr(ns, "max_usd", None),
                        batch_max_calls=getattr(ns, "batch_max_calls", None),
                        batch_max_tokens=getattr(ns, "batch_max_tokens", None),
                        on_event=(_on_batch_event if events is not None else None),
                        on_batch_started=(
                            _on_batch_started if events is not None else None),
                    )
                elif action == "retry":
                    payload = batch.retry_batch(
                        ids[0], data_dir,
                        max_calls=getattr(ns, "max_calls", None),
                        max_tokens=getattr(ns, "max_tokens", None),
                        max_usd=getattr(ns, "max_usd", None),
                        batch_max_calls=getattr(ns, "batch_max_calls", None),
                        batch_max_tokens=getattr(ns, "batch_max_tokens", None),
                        on_event=(_on_batch_event if events is not None else None),
                        on_batch_started=(
                            _on_batch_started if events is not None else None),
                    )
            else:
                raise batch._fail(
                    "invalid_arguments", f"未知的 batch 操作：{action or '（空）'}。",
                    hint="支持 plan / run / resume / retry / status。",
                    exit_code=2)
    except CliCommandError as exc:
        if events is not None:
            events.error_code = exc.code
        return entry._emit_error(
            exc.code, str(exc), json_mode=json_mode, command="batch",
            exit_code=exc.exit_code,
            hint=exc.hint or "检查参数或路径；用 folith schema batch --json 查看用法。",
            next_command=exc.next_command,
            details=exc.details or None, extra=exc.extra or None)
    result = {
        "schema_version": entry.SCHEMA_VERSION,
        "command": "batch",
        "data_dir": str(data_dir),
        **payload,
    }
    if events is not None:
        events.result_status = str(result.get("status") or "")
    if json_mode:
        entry._write_json(result)
    elif action == "plan":
        entry._write_text(batch.render_plan(result))
    elif action == "status" and isinstance(result.get("batches"), list):
        entry._write_text(batch.render_batch_list(result))
    else:
        entry._write_text(batch.render_batch(result))
    if action in ("run", "resume", "retry"):
        code = result.get("exit_code")
        return int(code) if isinstance(code, int) and not isinstance(code, bool) else 0
    return 0
