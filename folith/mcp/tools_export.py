"""MCP export tool for a working review copy (#485, B6).

The tool is a pure protocol handler: it validates arguments, reads the
user-selected export folder from the access grant (the Agent can never pass a
path), and delegates to ``operations.export_review_copy``.  The service
registration point wraps every call in the access gate and call log; this
module never writes stdout/stderr and never touches paths directly.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Tuple


@dataclass(frozen=True)
class ExportTool:
    """One registered non-read tool (definition + pure handler)."""

    name: str
    definition: Dict[str, Any]
    handler: Callable[..., Dict[str, Any]]
    access_kind: str
    needs_visible_projects: bool = False
    needs_grant: bool = False
    require_export: bool = False
    slow: bool = False


def _invalid(message: str) -> Exception:
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415

    return CliCommandError("invalid_arguments", message,
                           hint="请检查工具参数后重试。", exit_code=2)


def _task_id(arguments: Mapping[str, Any]) -> str:
    present = [name for name in ("task_id", "job_id") if name in arguments]
    if not present:
        raise _invalid("缺少必填参数 task_id。")
    values = [arguments[name] for name in present]
    if any(not isinstance(value, str) for value in values):
        raise _invalid("task_id 必须是非空字符串。")
    normalized = {value.strip() for value in values}
    if len(normalized) > 1:
        raise _invalid("task_id 与 job_id 指向不同任务。")
    job_id = next(iter(normalized))
    from folith.job_ids import is_valid_job_id  # noqa: PLC0415

    if not is_valid_job_id(job_id):
        from folith.application.cli_run import CliCommandError  # noqa: PLC0415

        raise CliCommandError(
            "job_not_found", "任务不存在或任务 ID 无效。",
            hint="用 list_tasks 查看可访问的任务 ID。", exit_code=2)
    return job_id


def export_review_copy(data_dir: Path, arguments: Dict[str, Any],
                       allowed_project_ids: Tuple[str, ...],
                       grant_project_id: str = "",
                       grant: Any = None) -> Dict[str, Any]:
    """Export a fresh working review-copy subfolder; no freeze, no paths in."""
    unknown = sorted(str(key) for key in arguments
                     if key not in {"task_id", "job_id"})
    if unknown:
        raise _invalid("不支持的参数：" + ", ".join(unknown))
    job_id = _task_id(arguments)
    export_dir = str(getattr(grant, "export_dir", "") or "")
    from folith.application import operations  # noqa: PLC0415

    return operations.export_review_copy(
        job_id, Path(data_dir), export_dir=export_dir,
        source=operations.SOURCE_MCP)


def _definition() -> Dict[str, Any]:
    return {
        "name": "export_review_copy",
        "title": "Export review copy",
        "description": (
            "Export a working review copy of one task into a new subfolder of "
            "the user-selected export folder. Never freezes, overwrites or "
            "changes the task; the Agent cannot pass a path. Returns file "
            "names and sizes only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "Task (job) ID returned by list_tasks.",
                },
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
    }


EXPORT_TOOLS: Tuple[ExportTool, ...] = (
    ExportTool(
        name="export_review_copy",
        definition=_definition(),
        handler=export_review_copy,
        access_kind="task",
        needs_grant=True,
        require_export=True,
        slow=True,
    ),
)


def tool_definitions() -> List[Dict[str, Any]]:
    """Return export tool definitions in the fixed registry order."""
    return [deepcopy(tool.definition) for tool in EXPORT_TOOLS]


__all__ = [
    "EXPORT_TOOLS",
    "ExportTool",
    "export_review_copy",
    "tool_definitions",
]
