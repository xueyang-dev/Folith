"""``folith glossary|tm|style import|export`` routing and human output (#1062 C3/C4).

The three existing project-query commands gain ``import`` and ``export``
actions.  The module only orchestrates the CLI contract; writes go through
:mod:`folith.application.asset_import` and exports through
:mod:`folith.application.asset_export`.  It never imports ``core`` or Qt.
"""
from __future__ import annotations

import argparse
import contextlib
import sys
from typing import Any, Dict, Optional

DEFAULT_ACTIONS = {"glossary": "list", "tm": "search", "style": "show"}


def add_import_arguments(command: str, child: argparse.ArgumentParser) -> None:
    """Add import/export arguments while the shared query parser is built."""
    child.add_argument("file", metavar="FILE", nargs="?", default=None,
                       help="import：要导入的文件路径")
    child.add_argument("--file", dest="import_file", default=None,
                       help="import：要导入的文件路径（也可作为位置参数）")
    child.add_argument("--apply", action="store_true",
                       help="import：真正写入；省略时只预览，不修改任何文件")
    if command == "style":
        child.add_argument("--replace", dest="replace",
                           action="store_true",
                           help="style import：项目已有内容时明确选择整份替换"
                                "（替换前先保存旧内容备份）")
    child.add_argument("--output", "-o", dest="output", default=None,
                       help="export：输出文件路径（也可作为位置参数 FILE）")
    child.add_argument("--format", dest="format", default=None,
                       help="export：glossary 为 xlsx/tbx，tm 为 tmx，"
                            "style 为 markdown/md（省略按输出后缀）")


def _render_preview(command: str, result: Dict[str, Any]) -> list[str]:
    counts = result.get("counts") or {}
    lines = [
        f"导入预览（未写入）：{result.get('kind') or command} · "
        f"{result.get('name') or result.get('path') or ''}",
        f"项目：{result.get('project_id') or '未分类（全局）'}",
        f"计数：总计 {counts.get('total', 0)} / 新增 {counts.get('added', 0)} / "
        f"冲突 {counts.get('conflicts', 0)} / 跳过 {counts.get('skipped', 0)} / "
        f"拒绝 {counts.get('rejected', 0)}",
    ]
    for row in result.get("added_entries") or []:
        if not isinstance(row, dict):
            continue
        entry = row.get("entry") if isinstance(row.get("entry"), dict) else {}
        if entry:
            extra = []
            if entry.get("forbidden"):
                extra.append("禁用：" + "、".join(str(x) for x in entry["forbidden"]))
            aliases = entry.get("source_aliases") or []
            if aliases:
                extra.append("别名：" + "、".join(str(x) for x in aliases))
            suffix = ("（" + "；".join(extra) + "）") if extra else ""
            lines.append(
                f"  + {entry.get('source')} -> {entry.get('target')} "
                f"[{entry.get('status') or 'provisional'}]{suffix}")
        elif row.get("field"):
            lines.append(
                f"  + 字段 {row.get('field')}：{row.get('value') or row.get('word') or ''}")
    for row in result.get("conflict_details") or []:
        if not isinstance(row, dict):
            continue
        lines.append(
            f"  ! 冲突：{row.get('source')}（已有 {row.get('local')}，"
            f"导入 {row.get('incoming')}）")
    for row in result.get("rejected_details") or []:
        if isinstance(row, dict):
            lines.append(f"  - 拒绝：{row.get('reason')}：{row.get('message')}")
    lines.append("加上 --apply 才写入；本次未修改任何文件。")
    return lines


def _render_applied(command: str, result: Dict[str, Any]) -> list[str]:
    counts = result.get("counts") or {}
    added = int(counts.get("added", result.get("written", 0)) or 0)
    lines = [
        ("导入完成（已写入）：" if result.get("changed") else "导入完成（新增 0）：")
        + f"{result.get('kind') or command} · {result.get('name') or ''}",
        f"项目：{result.get('project_id') or '未分类（全局）'}",
        f"计数：总计 {counts.get('total', 0)} / 新增 {added} / "
        f"冲突 {counts.get('conflicts', 0)} / 跳过 {counts.get('skipped', 0)} / "
        f"拒绝 {counts.get('rejected', 0)}",
    ]
    if result.get("replace_requested"):
        if result.get("replaced"):
            lines.append("已按 --replace 整份替换风格指南。")
        if result.get("backup_path"):
            lines.append(f"旧内容备份：{result.get('backup_path')}")
    if result.get("written") is not None:
        lines.append(f"实际写入条目：{result.get('written')}")
    return lines


def render_import(command: str, result: Dict[str, Any]) -> str:
    if result.get("dry_run"):
        return "\n".join(_render_preview(command, result))
    return "\n".join(_render_applied(command, result))


def render_export(command: str, result: Dict[str, Any]) -> str:
    lines = [
        f"导出完成：{result.get('kind') or command} · "
        f"{result.get('format') or ''}",
        f"项目：{result.get('project_id') or '未分类（全局）'}"
        + (f" · {result.get('project_name')}"
           if result.get("project_name") else ""),
        f"文件：{result.get('path') or result.get('output') or ''}"
        f"（{result.get('bytes', 0)} 字节）",
        f"条目：{result.get('count', 0)}",
    ]
    unsupported = result.get("unsupported_fields") or []
    if unsupported:
        lines.append("存不下的字段：" + "、".join(str(item) for item in unsupported))
    for warning in result.get("warnings") or []:
        lines.append(str(warning))
    return "\n".join(lines)


def _resolve_project(core: Any, ref: Any) -> Optional[Dict[str, Any]]:
    label = str(ref or "").strip()
    if not label:
        return None
    if core.is_system_project_id(label):
        return core.load_project(core.SYSTEM_PROJECT_ID) or core.system_project_view()
    record = core.load_project(label)
    if record is None:
        record = core.find_project_by_name(label)
    return record


def _dispatch_import(command: str, ns: Any, json_mode: bool,
                     data_dir: Any, events: Optional[Any] = None) -> int:
    from folith.application import asset_import  # noqa: PLC0415
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415
    from folith.application.inspection import pin_data_dir  # noqa: PLC0415
    from folith.cli import entry  # noqa: PLC0415

    def fail(code: str, message: str, *, hint: str = "",
             next_command: str = "", exit_code: Optional[int] = None,
             details: Optional[Dict[str, Any]] = None) -> int:
        if events is not None:
            events.error_code = code
        return entry._emit_error(
            code, message, json_mode=json_mode, command=command,
            exit_code=exit_code,
            hint=hint or "用 folith schema " + command + " --json 查看导入用法。",
            next_command=next_command or entry.schema_command(command),
            details=details)

    positional = getattr(ns, "file", None)
    flagged = getattr(ns, "import_file", None)
    if positional and flagged and str(positional) != str(flagged):
        return fail("invalid_arguments", "同时给出了两个不同的导入文件路径。",
                    hint="只提供位置参数 FILE 或 --file 其中一个。")
    source = str(flagged if flagged is not None else (positional or "")).strip()
    if not source:
        return fail("invalid_arguments",
                    f"{command} import 需要指定要导入的文件路径。",
                    hint=f"用法：folith {command} import <文件> --project <项目 ID> "
                         + ("--replace --apply" if command == "style" else "--apply")
                         + " --json")
    project_ref = getattr(ns, "project", None)
    project_record = None
    if command in ("glossary", "style") and not str(project_ref or "").strip():
        return fail("invalid_arguments",
                    f"{command} import 必须通过 --project 指定项目 ID。",
                    hint="用 folith projects list --json 查找真实项目 ID。",
                    next_command="folith projects list --json")
    pin_data_dir(data_dir)
    try:
        from folith.application.inspection import _core  # noqa: PLC0415

        core = _core()
        project_record = _resolve_project(core, project_ref)
    except Exception as exc:  # noqa: BLE001 - read failure must not leak traceback
        return fail("internal_error", type(exc).__name__, exit_code=1,
                    hint="请检查数据目录后重试。")
    if str(project_ref or "").strip() and project_record is None:
        return fail("project_not_found", f"项目不存在：{project_ref}",
                    hint="项目 ID 写错或项目已被删除；用 folith projects list --json 查看真实 ID。",
                    next_command="folith projects list --json", exit_code=2)
    if command == "glossary" and project_record is not None \
            and project_record.get("is_system"):
        return fail("invalid_arguments",
                    f"「{project_record.get('name') or '未分类'}」不保存术语；请先选择具体项目。",
                    hint="用 folith projects list --json 查看项目。")
    if command == "style" and project_record is not None \
            and project_record.get("is_system"):
        return fail("invalid_arguments",
                    f"「{project_record.get('name') or '未分类'}」不保存风格指南；请先选择具体项目。",
                    hint="用 folith projects list --json 查看项目。")
    resolved_project_id = (str(project_record.get("project_id") or "")
                           if project_record is not None else None)
    if command == "tm" and project_record is not None:
        resolved_project_id = str(project_record.get("project_id") or "")
    target = getattr(ns, "target_lang", None)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            payload = asset_import.apply_import(
                source, project_id=resolved_project_id, target_lang=str(target or ""),
                kind=command, apply=bool(getattr(ns, "apply", False)),
                replace=bool(getattr(ns, "replace", False)
                             if command == "style" else False),
                data_dir=data_dir)
    except CliCommandError as exc:
        return fail(exc.code, str(exc), hint=exc.hint,
                    next_command=exc.next_command, exit_code=exc.exit_code,
                    details=getattr(exc, "details", None))
    except FileNotFoundError as exc:
        return fail("invalid_source", str(exc),
                    hint="检查文件路径是否存在后重试。")
    except ValueError as exc:
        return fail("invalid_arguments", str(exc))
    except OSError as exc:
        return fail("invalid_source", f"无法读取或写入导入文件：{exc}",
                    hint="检查文件与数据目录权限后重试。")
    except Exception as exc:  # noqa: BLE001 - never leak a raw traceback
        return fail("internal_error", type(exc).__name__, exit_code=1,
                    hint="导入失败；请检查数据后重试。")
    if bool(getattr(ns, "apply", False)) and not payload.get("ok", True):
        return fail("invalid_source",
                    str(payload.get("error") or "导入文件无法解析。"),
                    hint="先用不带 --apply 的预览查看具体错误与行号。")
    result = {
        "schema_version": entry.SCHEMA_VERSION,
        "command": command,
        "action": "import",
        "data_dir": str(data_dir),
        **payload,
    }
    if project_record is not None:
        result.setdefault("project_name", str(project_record.get("name") or ""))
        result.setdefault("is_system", bool(project_record.get("is_system")))
    if json_mode:
        entry._write_json(result)
    else:
        entry._write_text(render_import(command, result))
    return 0


def _dispatch_export(command: str, ns: Any, json_mode: bool,
                     data_dir: Any, events: Optional[Any] = None) -> int:
    from folith.application import asset_export  # noqa: PLC0415
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415
    from folith.application.inspection import _core, pin_data_dir  # noqa: PLC0415
    from folith.cli import entry  # noqa: PLC0415

    def fail(code: str, message: str, *, hint: str = "",
             next_command: str = "", exit_code: Optional[int] = None,
             details: Optional[Dict[str, Any]] = None) -> int:
        if events is not None:
            events.error_code = code
        return entry._emit_error(
            code, message, json_mode=json_mode, command=command,
            exit_code=exit_code,
            hint=hint or "用 folith schema " + command + " --json 查看导出用法。",
            next_command=next_command or entry.schema_command(command),
            details=details)

    positional = getattr(ns, "file", None)
    flagged = getattr(ns, "output", None)
    if positional and flagged and str(positional) != str(flagged):
        return fail(
            "invalid_arguments", "同时给出了两个不同的输出文件路径。",
            hint="只提供位置参数 FILE 或 --output 其中一个。")
    output = str(flagged if flagged is not None else (positional or "")).strip()
    if not output:
        return fail(
            "invalid_arguments", f"{command} export 需要指定输出文件路径。",
            hint=f"用法：folith {command} export --project <项目 ID> "
                 f"--output <文件> --format "
                 + ("xlsx" if command == "glossary" else
                    "tmx" if command == "tm" else "markdown")
                 + " --json")
    project_ref = getattr(ns, "project", None)
    if command in ("glossary", "style") and not str(project_ref or "").strip():
        return fail(
            "invalid_arguments", f"{command} export 必须通过 --project 指定项目 ID。",
            hint="用 folith projects list --json 查找真实项目 ID。",
            next_command="folith projects list --json")
    pin_data_dir(data_dir)
    try:
        core = _core()
        project_record = _resolve_project(core, project_ref)
    except Exception as exc:  # noqa: BLE001 - read failure must not leak traceback
        return fail("internal_error", type(exc).__name__, exit_code=1,
                    hint="请检查数据目录后重试。")
    if str(project_ref or "").strip() and project_record is None:
        return fail(
            "project_not_found", f"项目不存在：{project_ref}",
            hint="项目 ID 写错或项目已被删除；用 folith projects list --json 查看真实 ID。",
            next_command="folith projects list --json", exit_code=2)
    if command in ("glossary", "style") and project_record is not None \
            and project_record.get("is_system"):
        label = "术语" if command == "glossary" else "风格指南"
        return fail(
            "invalid_arguments",
            f"「{project_record.get('name') or '未分类'}」不保存{label}；"
            "请先选择具体项目。",
            hint="用 folith projects list --json 查看项目。")
    resolved_project_id = (str(project_record.get("project_id") or "")
                           if project_record is not None else None)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            payload = asset_export.export_asset(
                command, project_id=resolved_project_id, output=output,
                format=str(getattr(ns, "format", None) or ""),
                data_dir=data_dir)
    except CliCommandError as exc:
        return fail(exc.code, str(exc), hint=exc.hint,
                    next_command=exc.next_command, exit_code=exc.exit_code,
                    details=getattr(exc, "details", None))
    except FileNotFoundError as exc:
        return fail("invalid_source", str(exc),
                    hint="检查输出目录是否存在后重试。")
    except ValueError as exc:
        return fail("invalid_arguments", str(exc))
    except OSError as exc:
        return fail("export_not_ready", f"无法写入导出文件：{exc}",
                    hint="检查输出目录与权限后另选路径重试。")
    except Exception as exc:  # noqa: BLE001 - never leak a raw traceback
        return fail("internal_error", type(exc).__name__, exit_code=1,
                    hint="导出失败；请检查数据目录后重试。")
    result = {
        "schema_version": entry.SCHEMA_VERSION,
        "command": command,
        "action": "export",
        "data_dir": str(data_dir),
        **payload,
    }
    if project_record is not None:
        result.setdefault("project_name", str(project_record.get("name") or ""))
        result.setdefault("is_system", bool(project_record.get("is_system")))
    if json_mode:
        entry._write_json(result)
    else:
        entry._write_text(render_export(command, result))
    return 0


def dispatch(ns: Any, json_mode: bool, events: Optional[Any] = None) -> int:
    from folith.cli import entry  # noqa: PLC0415
    from folith.application import cli_project_queries  # noqa: PLC0415
    from folith.application.inspection import (  # noqa: PLC0415
        DataDirUnusableError,
        resolve_data_dir,
    )

    command = str(getattr(ns, "command", "") or "")
    action = str(getattr(ns, "action", None) or DEFAULT_ACTIONS.get(command, ""))
    try:
        data_dir = resolve_data_dir(getattr(ns, "data_dir", None))
    except DataDirUnusableError as exc:
        if events is not None:
            events.error_code = "data_dir_unusable"
        return entry._emit_error(
            "data_dir_unusable", str(exc), json_mode=json_mode, command=command,
            hint=entry._HINTS["data_dir_unusable"],
            next_command=entry.schema_command(command))
    if action == "import":
        return _dispatch_import(command, ns, json_mode, data_dir, events)
    if action == "export":
        return _dispatch_export(command, ns, json_mode, data_dir, events)
    # Non-import actions stay on the legacy query path in entry; this fallback
    # keeps direct registry.dispatch callers working as well.
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415
    from folith.cli import project_queries  # noqa: PLC0415

    try:
        with contextlib.redirect_stdout(sys.stderr):
            payload = cli_project_queries.query_view(command, data_dir, ns)
        result = {
            "schema_version": entry.SCHEMA_VERSION,
            "command": command,
            "data_dir": str(data_dir),
            **payload,
        }
    except CliCommandError as exc:
        if events is not None:
            events.error_code = exc.code
        return entry._emit_error(
            exc.code, str(exc), json_mode=json_mode, command=command,
            exit_code=exc.exit_code,
            hint=exc.hint or entry._HINTS.get(
                exc.code, "请检查命令参数，详见 folith schema --json。"),
            next_command=(exc.next_command
                          or entry._default_next_command(
                              exc.code, command, ns, str(data_dir))),
            details=getattr(exc, "details", None),
            extra=getattr(exc, "extra", None))
    if json_mode:
        entry._write_json(result)
    else:
        entry._write_text(project_queries.render(command, result))
    return 0
