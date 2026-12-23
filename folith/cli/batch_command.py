"""``folith batch plan`` command routing, schema and human output.

The command is a thin application-layer wrapper: it never imports core or Qt
and never sends model requests.  Registration follows A1's one-line table in
``folith.cli.registry``.
"""
from __future__ import annotations

import argparse
from typing import Any, Optional

_RESULT_ITEM_SCHEMA = {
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

COMMAND = {
    "summary": "批量预览文件夹或文件列表：新译/续译/已完成/坏文件、预计用量与各自输出目录（不发请求、不写文件）",
    "arguments": [
        {"name": "action", "type": "string", "required": True,
         "description": "操作：plan（只预览，不发请求、不写文件）"},
        {"name": "PATH", "type": "string", "required": True,
         "description": "文件夹或文件路径（可传多个；文件夹会递归列出文件）"},
        {"name": "--target", "type": "string", "required": False,
         "description": "目标语言（默认简体中文）"},
        {"name": "--output", "type": "string", "required": True,
         "description": "批次输出根目录；每个文件各自使用一个子文件夹（预览不会创建目录）"},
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
        {"name": "--json", "type": "boolean", "required": False,
         "description": "输出单个 JSON 对象（stdout）；日志走 stderr"},
        {"name": "--data-dir", "type": "string", "required": False,
         "description": "覆盖数据目录（必须已存在且可用，不会悄悄换目录）"},
        {"name": "--events", "type": "string", "required": False,
         "description": "按 JSON Lines 向 stderr 写入进度事件（仅支持 jsonl；固定类型：started / stage / progress / waiting_human / usage / warning / finished）；stdout 仍只有单个最终 JSON 对象"},
    ],
    "result_schema": {
        "type": "object",
        "required": ["schema_version", "command", "data_dir", "action", "dry_run",
                     "target_lang", "output_root", "files", "counts",
                     "estimated_usage"],
        "properties": {
            "schema_version": {"type": "integer", "const": 1},
            "command": {"type": "string", "const": "batch"},
            "data_dir": {"type": ["string", "null"]},
            "action": {"type": "string", "const": "plan"},
            "dry_run": {"type": "boolean"},
            "requests_sent": {"type": "integer"},
            "target_lang": {"type": "string"},
            "preset": {"type": "string"},
            "source_lang": {"type": "string"},
            "style": {"type": "string"},
            "project_id": {"type": ["string", "null"]},
            "connection": {"type": "string"},
            "provider": {"type": "string"},
            "model": {"type": "string"},
            "base_url": {"type": "string"},
            "online": {"type": "boolean"},
            "privacy_mode": {"type": "boolean"},
            "privacy_blocked": {"type": "boolean"},
            "output_root": {"type": "string"},
            "output": {"type": "string"},
            "files": {"type": "array", "items": _RESULT_ITEM_SCHEMA},
            "jobs": {"type": "array", "items": {"type": "object"}},
            "counts": {
                "type": "object",
                "required": ["total", "new", "continue", "completed", "bad",
                             "conflict", "unique_jobs", "duplicate_files"],
                "properties": {
                    "total": {"type": "integer"},
                    "new": {"type": "integer"},
                    "continue": {"type": "integer"},
                    "completed": {"type": "integer"},
                    "bad": {"type": "integer"},
                    "conflict": {"type": "integer"},
                    "unique_jobs": {"type": "integer"},
                    "duplicate_files": {"type": "integer"},
                },
            },
            "estimated_usage": {
                "type": "object",
                "required": ["segment_count", "estimated_calls", "estimated_tokens"],
                "properties": {
                    "segment_count": {"type": "integer"},
                    "estimated_calls": {"type": "integer"},
                    "estimated_tokens": {"type": "integer"},
                },
            },
            "segment_count": {"type": "integer"},
            "estimated_calls": {"type": "integer"},
            "estimated_tokens": {"type": "integer"},
            "same_name_groups": {"type": "array", "items": {"type": "object"}},
            "duplicate_content_groups": {"type": "array", "items": {"type": "object"}},
        },
    },
}


def add_arguments(child: argparse.ArgumentParser) -> None:
    child.add_argument("action", metavar="ACTION", choices=("plan",),
                       help="操作：plan（只预览，不发请求、不写文件）")
    child.add_argument("paths", metavar="PATH", nargs="*",
                       help="文件夹或文件路径（可多个；文件夹递归列出文件）")
    child.add_argument("--target", default=None, help="目标语言")
    child.add_argument("--output", default=None, help="批次输出根目录")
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


def _data_dir_hint(*, explicit: bool) -> str:
    if explicit:
        return ("请确认 --data-dir 指向已存在且可读写的目录；"
                "本命令只读，不会创建或改写数据目录。")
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
    try:
        if action != "plan":
            raise CliCommandError(
                "invalid_arguments", f"未知的 batch 操作：{action or '（空）'}。",
                hint="目前只支持 folith batch plan <文件夹或文件...> --target <目标语言> --output <目录> --json",
                next_command="folith schema batch --json", exit_code=2)
        payload = batch.plan_batch(
            list(getattr(ns, "paths", None) or []), data_dir,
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
    if json_mode:
        entry._write_json(result)
    else:
        entry._write_text(batch.render_plan(result))
    return 0
