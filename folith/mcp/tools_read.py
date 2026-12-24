"""Read-only MCP tools for projects, tasks, segments, findings and reference
assets (glossary terms, translation memory, style guide) (#485).

The functions here are pure handlers: they validate arguments, call the
existing application read projections, and return plain JSON-serialisable
dictionaries.  They never write to stdout/stderr, never call the access gate
or sanitizer directly, and never persist anything.  ``folith.mcp.server`` is
the single registration point: every call is wrapped in
``access.guarded_tool_call`` before a handler runs and its result is returned.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 100
MAX_TASK_LIMIT = 500
DEFAULT_TERM_LIMIT = 100
MAX_TERM_LIMIT = 200
DEFAULT_MEMORY_LIMIT = 500
MAX_MEMORY_LIMIT = 500
DEFAULT_STYLE_LIMIT = 100
MAX_STYLE_LIMIT = 100


@dataclass(frozen=True)
class ReadTool:
    """One registered read tool (definition + pure handler)."""

    name: str
    definition: Dict[str, Any]
    handler: Callable[[Path, Dict[str, Any], Tuple[str, ...], str], Dict[str, Any]]
    access_kind: str
    needs_visible_projects: bool = False


def _invalid(message: str) -> Exception:
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415

    return CliCommandError("invalid_arguments", message,
                           hint="请检查工具参数后重试。", exit_code=2)


def _check_keys(arguments: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = sorted(str(key) for key in arguments if key not in allowed)
    if unknown:
        raise _invalid("不支持的参数：" + ", ".join(unknown))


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


def _optional_project_id(arguments: Mapping[str, Any]) -> str:
    present = [name for name in ("project_id", "project") if name in arguments]
    if not present:
        return ""
    values = [arguments[name] for name in present]
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise _invalid("project_id 必须是非空字符串。")
    normalized = {value.strip() for value in values}
    if len(normalized) > 1:
        raise _invalid("project_id 与 project 指向不同项目。")
    return next(iter(normalized))


def _required_project_id(arguments: Mapping[str, Any]) -> str:
    if not any(name in arguments for name in ("project_id", "project")):
        raise _invalid("缺少必填参数 project_id。")
    value = _optional_project_id(arguments)
    if not value:
        raise _invalid("project_id 必须是非空字符串。")
    return value


def _query_limit(arguments: Mapping[str, Any], *, default: int,
                 maximum: int) -> int:
    if "limit" not in arguments:
        return min(default, maximum)
    limit = _int_value(arguments.get("limit"), "limit")
    if limit < 1:
        raise _invalid("limit 必须是正整数。")
    return min(limit, maximum)


def _optional_string(arguments: Mapping[str, Any], names: Sequence[str], *,
                     field: str) -> Optional[str]:
    present = [name for name in names if name in arguments]
    if not present:
        return None
    values = [arguments[name] for name in present]
    if any(not isinstance(value, str) for value in values):
        raise _invalid(f"{field} 必须是字符串。")
    normalized = {value.strip() for value in values}
    if len(normalized) > 1:
        raise _invalid(f"{field} 参数值不一致。")
    return next(iter(normalized))


def _severity_argument(arguments: Mapping[str, Any]) -> Optional[str]:
    present = [name for name in ("severity", "severities") if name in arguments]
    if not present:
        return None
    values: List[str] = []
    for name in present:
        raw = arguments[name]
        if isinstance(raw, str):
            values.append(raw.strip())
        elif isinstance(raw, (list, tuple)) and all(
                isinstance(item, str) for item in raw):
            joined = ",".join(item.strip() for item in raw if item.strip())
            values.append(joined)
        else:
            raise _invalid("severity 必须是字符串或字符串列表。")
    if any(not value for value in values):
        raise _invalid("severity 不能为空。")
    if len(set(values)) > 1:
        raise _invalid("severity 与 severities 参数值不一致。")
    return values[0]


def _int_value(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(f"{field} 必须是整数。")
    return int(value)


def _page_limit(arguments: Mapping[str, Any], *,
                default: int = DEFAULT_PAGE_SIZE) -> int:
    present = [name for name in ("limit", "page_size") if name in arguments]
    if not present:
        return default
    values = [arguments[name] for name in present]
    parsed = [_int_value(value, "limit") for value in values]
    if len(set(parsed)) > 1:
        raise _invalid("limit 与 page_size 参数值不一致。")
    limit = parsed[0]
    if limit < 1:
        raise _invalid("limit 必须是正整数。")
    return min(limit, MAX_PAGE_SIZE)


def _page_start(arguments: Mapping[str, Any]) -> int:
    has_cursor = "cursor" in arguments
    has_offset = "offset" in arguments
    cursor: Optional[int] = None
    offset: Optional[int] = None
    if has_cursor:
        raw = arguments.get("cursor")
        if not isinstance(raw, str) or not raw.strip() or not raw.strip().isdigit():
            raise _invalid("cursor 必须是上一次返回的 next_cursor。")
        cursor = int(raw.strip())
    if has_offset:
        offset = _int_value(arguments.get("offset"), "offset")
        if offset < 0:
            raise _invalid("offset 必须是非负整数。")
    if cursor is not None and offset is not None and cursor != offset:
        raise _invalid("cursor 与 offset 参数值不一致。")
    return cursor if cursor is not None else (offset if offset is not None else 0)


def _fields_argument(arguments: Mapping[str, Any]) -> Optional[str]:
    if "fields" not in arguments:
        return None
    raw = arguments.get("fields")
    if isinstance(raw, str):
        fields = raw.strip()
    elif isinstance(raw, (list, tuple)):
        if any(not isinstance(item, str) for item in raw):
            raise _invalid("fields 必须是字符串或字符串列表。")
        fields = ",".join(item.strip() for item in raw if item.strip())
    else:
        raise _invalid("fields 必须是字符串或字符串列表。")
    if not fields:
        raise _invalid("fields 不能为空。")
    return fields


def _range_argument(arguments: Mapping[str, Any]) -> Tuple[int, Optional[int]]:
    raw = arguments.get("range")
    if not isinstance(raw, str) or raw.strip().count(":") != 1:
        raise _invalid("range 格式须为 A:B（0 起始半开区间）。")
    left, right = (part.strip() for part in raw.strip().split(":", 1))
    try:
        start = int(left) if left else 0
        end = int(right) if right else None
    except ValueError as exc:
        raise _invalid("range 必须是整数区间 A:B。") from exc
    if start < 0 or (end is not None and (end < 0 or end < start)):
        raise _invalid("range 须满足 0 <= A <= B。")
    return start, end


def _pagination_payload(*, offset: int, limit: int, returned: int,
                        next_offset: Optional[int], tool: str,
                        task_id: str, extra_args: Mapping[str, Any],
                        has_more: bool) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "offset": offset,
        "limit": limit,
        "has_more": bool(has_more),
        "truncated": bool(has_more),
        "next_cursor": str(next_offset) if has_more and next_offset is not None else None,
        "next_offset": next_offset if has_more else None,
    }
    if has_more and next_offset is not None:
        next_arguments: Dict[str, Any] = {
            "task_id": task_id,
            "cursor": str(next_offset),
            "limit": limit,
        }
        for key, value in extra_args.items():
            if value is not None:
                next_arguments[key] = value
        payload["next_page"] = {"tool": tool, "arguments": next_arguments}
    return payload


def _translate_job_not_found(func: Callable[[], Any]) -> Any:
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415

    try:
        return func()
    except Exception as exc:  # noqa: BLE001 - only the known not-found type is mapped
        if type(exc).__name__ == "JobNotFoundError":
            raise CliCommandError("job_not_found", str(exc),
                                  hint="用 list_tasks 查看可访问的任务 ID。",
                                  exit_code=2) from exc
        raise


def list_projects(data_dir: Path, arguments: Dict[str, Any],
                  allowed_project_ids: Tuple[str, ...],
                  grant_project_id: str = "") -> Dict[str, Any]:
    """List only existing, granted projects; never counts hidden ones."""
    _check_keys(arguments, set())
    from folith.application.cli_projects import projects_view  # noqa: PLC0415

    result = projects_view("list", None, Path(data_dir))
    allowed = set(allowed_project_ids)
    if grant_project_id:
        allowed &= {grant_project_id}
    projects: List[Dict[str, Any]] = []
    for item in result.get("projects") or []:
        if not isinstance(item, Mapping):
            continue
        if str(item.get("project_id") or "") in allowed:
            projects.append(dict(item))
    return {"action": "list", "count": len(projects), "projects": projects}


def list_tasks(data_dir: Path, arguments: Dict[str, Any],
               allowed_project_ids: Tuple[str, ...],
               grant_project_id: str = "") -> Dict[str, Any]:
    """List only tasks owned by granted/project-authorized projects."""
    _check_keys(arguments, {"project_id", "project", "status", "limit"})
    project_id = _optional_project_id(arguments)
    status = _optional_string(arguments, ("status",), field="status")
    limit: Optional[int] = None
    if "limit" in arguments:
        limit = _int_value(arguments.get("limit"), "limit")
        if limit < 1:
            raise _invalid("limit 必须是正整数。")
        limit = min(limit, MAX_TASK_LIMIT)
    if project_id and grant_project_id and project_id != grant_project_id:
        raise _invalid("project_id 与已授权项目不一致。")

    from folith.application.cli_query import list_jobs_query  # noqa: PLC0415

    result = _translate_job_not_found(
        lambda: list_jobs_query(Path(data_dir), status=status,
                                project=project_id or None))
    allowed = set(allowed_project_ids)
    if grant_project_id:
        allowed &= {grant_project_id}
    rows = []
    for row in result.get("jobs") or []:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("project_id") or "") in allowed:
            rows.append(dict(row))
    total = len(rows)
    if limit is not None:
        rows = rows[:limit]
    return {"jobs": rows, "count": len(rows), "total": total}


def get_task_status(data_dir: Path, arguments: Dict[str, Any],
                    allowed_project_ids: Tuple[str, ...],
                    grant_project_id: str = "") -> Dict[str, Any]:
    """Task status with blockers/reasons and available actions."""
    _check_keys(arguments, {"task_id", "job_id"})
    job_id = _task_id(arguments)

    from folith.application import operations  # noqa: PLC0415

    status = _translate_job_not_found(
        lambda: operations.read_status(
            job_id, Path(data_dir), source=operations.SOURCE_MCP))
    actions = _translate_job_not_found(
        lambda: operations.read_available_actions(
            job_id, None, source=operations.SOURCE_MCP))
    payload = dict(status)
    payload["available_actions"] = list(actions)
    payload.setdefault("task_id", job_id)
    return payload


def get_segments(data_dir: Path, arguments: Dict[str, Any],
                 allowed_project_ids: Tuple[str, ...],
                 grant_project_id: str = "") -> Dict[str, Any]:
    """Paginated read-only segment projection (source/target/status/locks)."""
    _check_keys(arguments, {
        "task_id", "job_id", "cursor", "offset", "limit", "page_size",
        "fields", "range",
    })
    job_id = _task_id(arguments)
    start = _page_start(arguments)
    limit = _page_limit(arguments)
    fields = _fields_argument(arguments)
    range_raw = arguments.get("range")
    range_start: Optional[int] = None
    range_end: Optional[int] = None
    if range_raw is not None:
        range_start, range_end = _range_argument(arguments)
        if not ("cursor" in arguments or "offset" in arguments):
            start = range_start

    from folith.application import operations  # noqa: PLC0415

    if range_raw is not None and range_end is None:
        probe = _translate_job_not_found(
            lambda: operations.read_segments(
                job_id, Path(data_dir), range_spec="0:0",
                source=operations.SOURCE_MCP))
        range_end = int(probe.get("segment_count") or probe.get("total") or 0)
    if range_start is not None and range_end is not None:
        if start < range_start:
            start = range_start
        limit = min(limit, max(1, range_end - start))
    page_end = start + limit
    range_spec = f"{start}:{page_end}"
    result = _translate_job_not_found(
        lambda: operations.read_segments(
            job_id, Path(data_dir), range_spec=range_spec,
            fields=fields, source=operations.SOURCE_MCP))
    total = int(result.get("segment_count", result.get("total") or 0) or 0)
    rows = list(result.get("segments") or [])
    returned_end = start + len(rows)
    ceiling = total if range_end is None else min(total, range_end)
    has_more = bool(rows) and returned_end < ceiling
    extra: Dict[str, Any] = {}
    if fields is not None:
        extra["fields"] = fields
    if isinstance(range_raw, str):
        extra["range"] = range_raw.strip()
    result.update(_pagination_payload(
        offset=start, limit=limit, returned=len(rows),
        next_offset=returned_end if has_more else None,
        tool="get_segments", task_id=job_id, extra_args=extra,
        has_more=has_more))
    result["total"] = total
    result["count"] = len(rows)
    return result


def get_findings(data_dir: Path, arguments: Dict[str, Any],
                 allowed_project_ids: Tuple[str, ...],
                 grant_project_id: str = "") -> Dict[str, Any]:
    """Paginated read-only review findings (no suggestion is changed here)."""
    _check_keys(arguments, {
        "task_id", "job_id", "cursor", "offset", "limit", "page_size",
        "severity", "severities",
    })
    job_id = _task_id(arguments)
    start = _page_start(arguments)
    limit = _page_limit(arguments)
    severity = _severity_argument(arguments)

    from folith.application.cli_review import findings_view  # noqa: PLC0415

    result = _translate_job_not_found(
        lambda: findings_view(job_id, Path(data_dir), severities=severity))
    all_rows = [dict(row) for row in result.get("findings") or []
                if isinstance(row, Mapping)]
    total = len(all_rows)
    page = all_rows[start:start + limit]
    returned_end = start + len(page)
    has_more = returned_end < total
    result["findings"] = page
    result["count"] = len(page)
    result["total"] = total
    extra: Dict[str, Any] = {}
    if severity is not None:
        extra["severity"] = severity
    result.update(_pagination_payload(
        offset=start, limit=limit, returned=len(page),
        next_offset=returned_end if has_more else None,
        tool="get_findings", task_id=job_id, extra_args=extra,
        has_more=has_more))
    return result


def lookup_terms(data_dir: Path, arguments: Dict[str, Any],
                 allowed_project_ids: Tuple[str, ...],
                 grant_project_id: str = "") -> Dict[str, Any]:
    """Search one authorized project's glossary without bulk export."""
    _check_keys(arguments, {
        "project_id", "project", "query", "keyword",
        "source_lang", "target_lang", "limit",
    })
    project_ref = _required_project_id(arguments)
    project_id = grant_project_id or project_ref
    query = _optional_string(arguments, ("query", "keyword"), field="query")
    source_lang = _optional_string(
        arguments, ("source_lang",), field="source_lang")
    target_lang = _optional_string(
        arguments, ("target_lang",), field="target_lang")
    limit = _query_limit(
        arguments, default=DEFAULT_TERM_LIMIT, maximum=MAX_TERM_LIMIT)

    from folith.application import operations  # noqa: PLC0415

    return operations.lookup_project_terms(
        Path(data_dir), project=project_id, query=query,
        source_lang=source_lang, target_lang=target_lang,
        limit=limit, source=operations.SOURCE_MCP)


def search_memory(data_dir: Path, arguments: Dict[str, Any],
                  allowed_project_ids: Tuple[str, ...],
                  grant_project_id: str = "") -> Dict[str, Any]:
    """Search one authorized project's reviewed translation memory (capped)."""
    _check_keys(arguments, {
        "project_id", "project", "query", "keyword",
        "direction", "sort", "source_lang", "target_lang", "limit",
    })
    project_ref = _required_project_id(arguments)
    project_id = grant_project_id or project_ref
    query = _optional_string(arguments, ("query", "keyword"), field="query")
    direction = _optional_string(
        arguments, ("direction",), field="direction") or "source"
    sort = _optional_string(arguments, ("sort",), field="sort") or "relevance"
    source_lang = _optional_string(
        arguments, ("source_lang",), field="source_lang")
    target_lang = _optional_string(
        arguments, ("target_lang",), field="target_lang")
    limit = _query_limit(
        arguments, default=DEFAULT_MEMORY_LIMIT, maximum=MAX_MEMORY_LIMIT)

    from folith.application import operations  # noqa: PLC0415

    return operations.lookup_project_tm(
        Path(data_dir), project=project_id, query=query,
        direction=direction, sort=sort,
        source_lang=source_lang, target_lang=target_lang,
        limit=limit, source=operations.SOURCE_MCP)


def get_style_guide(data_dir: Path, arguments: Dict[str, Any],
                    allowed_project_ids: Tuple[str, ...],
                    grant_project_id: str = "") -> Dict[str, Any]:
    """Read one authorized project's structured style guide and rules (capped)."""
    _check_keys(arguments, {
        "project_id", "project", "query", "keyword",
        "source_lang", "target_lang", "limit",
    })
    project_ref = _required_project_id(arguments)
    project_id = grant_project_id or project_ref
    query = _optional_string(arguments, ("query", "keyword"), field="query")
    source_lang = _optional_string(
        arguments, ("source_lang",), field="source_lang")
    target_lang = _optional_string(
        arguments, ("target_lang",), field="target_lang")
    limit = _query_limit(
        arguments, default=DEFAULT_STYLE_LIMIT, maximum=MAX_STYLE_LIMIT)

    from folith.application.cli_project_queries import style_show_view  # noqa: PLC0415

    return style_show_view(
        Path(data_dir), project=project_id, query=query,
        source_lang=source_lang, target_lang=target_lang, limit=limit)


def _definition(name: str, title: str, description: str,
                properties: Optional[Mapping[str, Any]] = None,
                required: Sequence[str] = ()) -> Dict[str, Any]:
    schema: Dict[str, Any] = {
        "type": "object",
        "properties": dict(properties or {}),
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": schema,
    }


_TASK_ID_PROPERTY = {
    "type": "string",
    "description": "Task (job) ID returned by list_tasks.",
}
_PROJECT_ID_PROPERTY = {
    "type": "string",
    "description": "Project ID returned by list_projects and allowed for this Agent.",
}
_QUERY_PROPERTY = {
    "type": "string",
    "description": "Optional keyword filter.",
}
_PAGINATION_PROPERTIES = {
    "cursor": {
        "type": "string",
        "description": "Opaque cursor from the previous page's next_cursor.",
    },
    "offset": {
        "type": "integer",
        "minimum": 0,
        "description": "Zero-based row offset (alternative to cursor).",
    },
    "limit": {
        "type": "integer",
        "minimum": 1,
        "maximum": MAX_PAGE_SIZE,
        "description": f"Rows per page (default/max {MAX_PAGE_SIZE}).",
    },
}

READ_TOOLS: Tuple[ReadTool, ...] = (
    ReadTool(
        name="list_projects",
        definition=_definition(
            "list_projects", "List projects",
            "List projects this Agent is allowed to read. Hidden projects "
            "are never counted or named.",
        ),
        handler=list_projects,
        access_kind="library",
        needs_visible_projects=True,
    ),
    ReadTool(
        name="list_tasks",
        definition=_definition(
            "list_tasks", "List tasks",
            "List tasks owned by allowed projects. Optionally filter by "
            "project_id or status.",
            {
                "project_id": {
                    "type": "string",
                    "description": "Optional allowed project ID.",
                },
                "status": {
                    "type": "string",
                    "description": "Optional task status filter.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_TASK_LIMIT,
                    "description": "Optional maximum number of tasks.",
                },
            },
        ),
        handler=list_tasks,
        access_kind="project_optional",
        needs_visible_projects=True,
    ),
    ReadTool(
        name="get_task_status",
        definition=_definition(
            "get_task_status", "Get task status",
            "Read one task's compact status: stage/progress, blockers and "
            "reason codes, next action, and available actions.",
            {"task_id": _TASK_ID_PROPERTY},
            required=("task_id",),
        ),
        handler=get_task_status,
        access_kind="task",
    ),
    ReadTool(
        name="get_segments",
        definition=_definition(
            "get_segments", "Get segments",
            "Read task segments with source, target, status, locks and "
            "provenance. Pages are capped; use next_cursor/next_page to "
            "continue.",
            {
                "task_id": _TASK_ID_PROPERTY,
                **_PAGINATION_PROPERTIES,
                "fields": {
                    "type": "string",
                    "description": "Optional comma-separated segment fields.",
                },
                "range": {
                    "type": "string",
                    "description": "Optional 0-based A:B half-open slice.",
                },
            },
            required=("task_id",),
        ),
        handler=get_segments,
        access_kind="task",
    ),
    ReadTool(
        name="get_findings",
        definition=_definition(
            "get_findings", "Get findings",
            "Read task review findings with evidence and repair suggestions. "
            "Read-only: no suggestion is changed here. Pages are "
            "capped; use next_cursor/next_page to continue.",
            {
                "task_id": _TASK_ID_PROPERTY,
                "severity": {
                    "type": "string",
                    "description": "Optional comma-separated severities: "
                                   "blocking, actionable, informational.",
                },
                **_PAGINATION_PROPERTIES,
            },
            required=("task_id",),
        ),
        handler=get_findings,
        access_kind="task",
    ),
    ReadTool(
        name="lookup_terms",
        definition=_definition(
            "lookup_terms", "Lookup terms",
            "Search a project's glossary/terms with status and origin. "
            "Read-only; keyword and language filters are optional and each "
            "call is capped (no whole-library export).",
            {
                "project_id": _PROJECT_ID_PROPERTY,
                "query": _QUERY_PROPERTY,
                "source_lang": {
                    "type": "string",
                    "description": "Optional source language filter.",
                },
                "target_lang": {
                    "type": "string",
                    "description": "Optional target language filter.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_TERM_LIMIT,
                    "description": f"Maximum entries (default {DEFAULT_TERM_LIMIT}, max {MAX_TERM_LIMIT}).",
                },
            },
            required=("project_id",),
        ),
        handler=lookup_terms,
        access_kind="project",
    ),
    ReadTool(
        name="search_memory",
        definition=_definition(
            "search_memory", "Search translation memory",
            "Search a project's reviewed translation memory (the same "
            "concordance engine as the workbench). Read-only; each call is "
            "capped (no whole-library export).",
            {
                "project_id": _PROJECT_ID_PROPERTY,
                "query": _QUERY_PROPERTY,
                "direction": {
                    "type": "string",
                    "enum": ["source", "target", "both"],
                    "description": "Search side: source, target or both.",
                },
                "sort": {
                    "type": "string",
                    "enum": ["relevance", "time"],
                    "description": "Sort by relevance or time.",
                },
                "source_lang": {
                    "type": "string",
                    "description": "Optional source language filter.",
                },
                "target_lang": {
                    "type": "string",
                    "description": "Optional target language filter.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_MEMORY_LIMIT,
                    "description": f"Maximum results (default {DEFAULT_MEMORY_LIMIT}, max {MAX_MEMORY_LIMIT}).",
                },
            },
            required=("project_id",),
        ),
        handler=search_memory,
        access_kind="project",
    ),
    ReadTool(
        name="get_style_guide",
        definition=_definition(
            "get_style_guide", "Get style guide",
            "Read a project's structured style guide and confirmed style "
            "rules (optionally filtered). Read-only; each call is capped.",
            {
                "project_id": _PROJECT_ID_PROPERTY,
                "query": _QUERY_PROPERTY,
                "source_lang": {
                    "type": "string",
                    "description": "Optional source language filter.",
                },
                "target_lang": {
                    "type": "string",
                    "description": "Optional target language filter.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_STYLE_LIMIT,
                    "description": f"Maximum style rules (default {DEFAULT_STYLE_LIMIT}, max {MAX_STYLE_LIMIT}).",
                },
            },
            required=("project_id",),
        ),
        handler=get_style_guide,
        access_kind="project",
    ),
)


def tool_definitions() -> List[Dict[str, Any]]:
    """Return tool definitions in the fixed, deterministic list order."""
    return [deepcopy(tool.definition) for tool in READ_TOOLS]


__all__ = [
    "DEFAULT_MEMORY_LIMIT",
    "DEFAULT_PAGE_SIZE",
    "DEFAULT_STYLE_LIMIT",
    "DEFAULT_TERM_LIMIT",
    "MAX_MEMORY_LIMIT",
    "MAX_PAGE_SIZE",
    "MAX_STYLE_LIMIT",
    "MAX_TERM_LIMIT",
    "READ_TOOLS",
    "ReadTool",
    "get_findings",
    "get_segments",
    "get_style_guide",
    "get_task_status",
    "list_projects",
    "list_tasks",
    "lookup_terms",
    "search_memory",
    "tool_definitions",
]
