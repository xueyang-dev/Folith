"""MCP suggestion tool (#485, B7).

Submits proposed translation changes as pending candidates through the
existing changeset path (``operations.submit_changeset``), preserving baseline,
lock and human-edit protection.  This module is a pure protocol handler: it
never writes stdout/stderr, never calls the access gate or call log directly,
and never changes working translation text.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Tuple


@dataclass(frozen=True)
class SuggestTool:
    """One registered suggestion tool (definition + pure handler)."""

    name: str
    definition: Dict[str, Any]
    handler: Callable[..., Dict[str, Any]]
    access_kind: str
    needs_visible_projects: bool = False
    needs_grant: bool = False
    require_suggestions: bool = False
    slow: bool = False


_CHANGE_FIELDS = (
    "segment_id", "base_hash", "target", "rationale", "author", "source",
    "base_source_hash",
)


_HUMAN_AUTHORS = frozenset({"user", "human", "用户", "人工", "译者"})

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


def _reject_human_authors(content: Any, data_dir: Path) -> None:
    """An agent must not sign a suggestion as if a person had written it."""
    from folith.application import cli_propose  # noqa: PLC0415

    for entry in cli_propose.parse_changes_content(content, data_dir):
        author = (entry.get("change") or {}).get("author")
        if isinstance(author, str) and author.strip().casefold() in _HUMAN_AUTHORS:
            raise _invalid(
                "author 不能使用保留署名（user、human、用户、人工、译者）；"
                "请填写 Agent 自己的名称。")


def submit_suggestions(data_dir: Path, arguments: Dict[str, Any],
                       allowed_project_ids: Tuple[str, ...],
                       grant_project_id: str = "") -> Dict[str, Any]:
    """Submit proposed changes as protected pending candidates (no working edit)."""
    allowed = {"task_id", "job_id", "suggestions", "changes", "content",
               "dry_run", *_CHANGE_FIELDS}
    unknown = sorted(str(key) for key in arguments if key not in allowed)
    if unknown:
        raise _invalid("不支持的参数：" + ", ".join(unknown))
    job_id = _task_id(arguments)
    dry_run = arguments.get("dry_run", False)
    if type(dry_run) is not bool:
        raise _invalid("dry_run 必须是布尔值。")
    containers = [name for name in ("suggestions", "changes", "content")
                  if name in arguments]
    flat_fields = [name for name in _CHANGE_FIELDS if name in arguments]
    if len(containers) > 1:
        raise _invalid("suggestions、changes、content 只能提供一个。")
    if containers:
        if flat_fields:
            raise _invalid("建议内容不能同时用容器参数和顶层变更字段提供。")
        content = arguments[containers[0]]
        if content is None:
            raise _invalid(containers[0] + " 不能为空。")
    elif flat_fields:
        content = {name: arguments[name] for name in flat_fields}
    else:
        raise _invalid("缺少必填参数 suggestions。")
    from folith.application import operations  # noqa: PLC0415

    _reject_human_authors(content, Path(data_dir))
    return operations.submit_changeset(
        job_id, Path(data_dir), dry_run=dry_run,
        source=operations.SOURCE_MCP, content=content)


def _definition() -> Dict[str, Any]:
    return {
        "name": "submit_suggestions",
        "title": "Submit suggestions",
        "description": (
            "Submit proposed translation changes for human review as pending "
            "candidates. Never changes working translations; locked, "
            "human-edited and stale-base segments are protected or rejected "
            "with reasons. Returns created, rejected and duplicate summaries."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "Task (job) ID returned by list_tasks.",
                },
                "suggestions": {
                    "type": "array",
                    "description": (
                        "Suggested changes; each object requires segment_id, "
                        "base_hash, target and author, and may include "
                        "rationale, source and base_source_hash."
                    ),
                    "items": {"type": "object"},
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "Validate and preview without writing candidates (default false).",
                },
            },
            "required": ["task_id", "suggestions"],
            "additionalProperties": False,
        },
    }


SUGGEST_TOOLS: Tuple[SuggestTool, ...] = (
    SuggestTool(
        name="submit_suggestions",
        definition=_definition(),
        handler=submit_suggestions,
        access_kind="task",
        require_suggestions=True,
    ),
)


def tool_definitions() -> List[Dict[str, Any]]:
    """Return suggestion tool definitions in the fixed registry order."""
    return [deepcopy(tool.definition) for tool in SUGGEST_TOOLS]


__all__ = [
    "SUGGEST_TOOLS",
    "SuggestTool",
    "submit_suggestions",
    "tool_definitions",
]
