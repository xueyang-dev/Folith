"""``folith projects`` command arguments, dispatch and human output.

Registered in :mod:`folith.cli.registry` under ``projects`` so the existing
``list``/``show`` actions and the new ``create`` action share one parser and
one output contract.  All writes go through ``folith.application``.
"""
from __future__ import annotations

from typing import Any, Dict

SUMMARY = (
    "只读列出真实项目 ID、名称与任务归属；show 查看单个项目；"
    "create 创建项目（支持 --dry-run 预览）"
)
ARGUMENTS = [
    {"name": "ACTION", "type": "string", "required": False,
     "description": "list（默认）、show 或 create"},
    {"name": "PROJECT", "type": "string", "required": False,
     "description": "项目 ID（show 必填）"},
    {"name": "--name", "type": "string", "required": False,
     "description": "create 必填：项目名称（唯一）"},
    {"name": "--source", "type": "string", "required": False,
     "description": "create 必填：原文语言（如 English / 简体中文）"},
    {"name": "--target", "type": "string", "required": False,
     "description": "create 必填：目标语言（如 简体中文 / English）"},
    {"name": "--dry-run", "type": "boolean", "required": False,
     "description": "create：只预览将创建的项目，不写入"},
]


def add_arguments(child: Any) -> None:
    child.add_argument(
        "action", metavar="ACTION", nargs="?",
        choices=("list", "show", "create"), default="list",
        help="可选操作：list 列出项目（默认），show 查看单个项目，create 创建项目")
    child.add_argument(
        "project", metavar="PROJECT", nargs="?", default=None,
        help="项目 ID（show 必填）")
    child.add_argument(
        "--name", default=None, help="create 必填：项目名称（唯一）")
    child.add_argument(
        "--source", default=None, help="create 必填：原文语言（如 English / 简体中文）")
    child.add_argument(
        "--target", default=None, help="create 必填：目标语言（如 简体中文 / English）")
    child.add_argument(
        "--dry-run", action="store_true", help="create：只预览将创建的项目，不写入")


def render_create(result: Dict[str, Any]) -> str:
    project = result.get("project") or result
    preview = bool(result.get("dry_run"))
    lines = [
        ("预览（未写入）：" if preview else "已创建项目：")
        + str(project.get("project_id") or ""),
        f"名称：{project.get('name') or ''}",
        f"语言方向：{project.get('source_lang') or ''} → "
        f"{project.get('target_lang') or ''}",
    ]
    if preview:
        lines.append("未写入任何文件；去掉 --dry-run 后才会创建项目。")
    return "\n".join(lines)


def dispatch(ns: Any, json_mode: bool, events: Any = None) -> int:
    from folith.cli import entry  # noqa: PLC0415 - reuse the single output contract
    from folith.application import cli_projects  # noqa: PLC0415
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415
    from folith.application.inspection import (  # noqa: PLC0415
        DataDirUnusableError,
        resolve_data_dir,
    )
    from folith.store_lock import StoreLockTimeout  # noqa: PLC0415

    action = str(getattr(ns, "action", "list") or "list")
    if action != "create":
        invalid = [
            flag for flag, present in (
                ("--name", getattr(ns, "name", None) is not None),
                ("--source", getattr(ns, "source", None) is not None),
                ("--target", getattr(ns, "target", None) is not None),
                ("--dry-run", bool(getattr(ns, "dry_run", False))),
            ) if present
        ]
        if invalid:
            if events is not None:
                events.error_code = "invalid_arguments"
            return entry._emit_error(
                "invalid_arguments",
                f"projects {action} 不接受创建参数：{'、'.join(invalid)}。",
                json_mode=json_mode, command="projects", exit_code=2,
                hint=("创建项目请用：folith projects create --name <名称> "
                      "--source <原文语言> --target <目标语言> [--dry-run] --json"),
                next_command=entry.schema_command("projects"))
    try:
        data_dir = resolve_data_dir(getattr(ns, "data_dir", None))
    except DataDirUnusableError as exc:
        if events is not None:
            events.error_code = "data_dir_unusable"
        return entry._emit_error(
            "data_dir_unusable", str(exc), json_mode=json_mode,
            command="projects", hint=entry._HINTS["data_dir_unusable"],
            next_command=entry.schema_command("projects"))
    data_dir_text = str(data_dir)
    try:
        if action == "create":
            payload = cli_projects.create_project_view(
                data_dir,
                name=getattr(ns, "name", None),
                source_lang=getattr(ns, "source", None),
                target_lang=getattr(ns, "target", None),
                preview=bool(getattr(ns, "dry_run", False)),
            )
        else:
            payload = cli_projects.projects_view(
                action, getattr(ns, "project", None), data_dir)
        result = {
            "schema_version": entry.SCHEMA_VERSION,
            "command": "projects",
            "data_dir": data_dir_text,
            **payload,
        }
    except CliCommandError as exc:
        if events is not None:
            events.error_code = exc.code
        return entry._emit_error(
            exc.code, str(exc), json_mode=json_mode, command="projects",
            exit_code=exc.exit_code,
            hint=exc.hint or entry._HINTS.get(
                exc.code, "请检查命令参数，详见 folith schema projects --json。"),
            next_command=(exc.next_command
                          or entry._default_next_command(
                              exc.code, "projects", ns, data_dir_text)),
            details=getattr(exc, "details", None),
            extra=getattr(exc, "extra", None))
    except StoreLockTimeout as exc:
        if events is not None:
            events.error_code = "lock_timeout"
        return entry._emit_error(
            "lock_timeout", str(exc), json_mode=json_mode, command="projects",
            hint="项目列表正被另一个 Folith 进程占用；请稍后重试。",
            next_command=entry.schema_command("projects", data_dir_text))
    except Exception as exc:  # noqa: BLE001 - never leak raw traceback/credentials
        if events is not None:
            events.error_code = "internal_error"
        if action == "create":
            hint = "创建项目失败；请检查数据目录是否完整且可写后重试。"
            next_command = entry.schema_command("projects", data_dir_text)
        else:
            hint = "读取失败；请检查任务目录是否完整。"
            next_command = entry.jobs_command(data_dir_text)
        return entry._emit_error(
            "internal_error", type(exc).__name__, json_mode=json_mode,
            command="projects", exit_code=1,
            hint=hint, next_command=next_command)
    if action == "create":
        if json_mode:
            entry._write_json(result)
        else:
            entry._write_text(render_create(result))
    else:
        entry._emit_result("projects", result, json_mode=json_mode)
    return 0
