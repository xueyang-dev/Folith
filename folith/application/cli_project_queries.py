"""Read-only CLI queries for project glossary, translation memory and style (#1060).

These commands answer what an agent reviewer can rely on in one project:

* ``glossary list``   — project-level terms with approval/lock status;
* ``tm search``       — the same bilingual concordance engine as the workbench,
  scoped to the selected project's translation memory;
* ``style show``      — the structured style guide and confirmed style rules.

They import ``core`` lazily, never call a model, never write or migrate a data
directory and never lock task state.  Empty matches stay a normal zero-count
result; a missing project is a stable ``project_not_found`` error so scripts can
tell the two apart.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

DEFAULT_GLOSSARY_LIMIT = 100
_EMPTY_TM_QUERY = "未给检索词，没有列出任何记忆；请用 --query 指定要找的词。"
DEFAULT_TM_LIMIT = 500
DEFAULT_STYLE_LIMIT = 100

TERM_STATUS_LABELS = {
    "candidate": "候选",
    "provisional": "暂定",
    "locked": "已锁定",
    "rejected": "已拒绝",
}
TERM_BEHAVIOR_LABELS = {"translate": "翻译", "preserve": "保留原文"}


def _core():
    import core  # noqa: PLC0415 - same lazy boundary as the rest of application

    return core


def _fail(code: str, message: str, **kw: Any):
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415

    return CliCommandError(code, message, **kw)


def _resolve_limit(value: Any, default: int, flag: str = "--limit") -> int:
    if value is None:
        return int(default)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise _fail(
            "invalid_arguments", f"{flag} 需要整数：{value!r}。",
            hint="用正整数限制返回条数，例如 --limit 50。",
            next_command="folith schema --json") from exc
    if number < 0:
        raise _fail(
            "invalid_arguments", f"{flag} 不能为负数：{number}。",
            hint="用非负整数限制返回条数，例如 --limit 50。",
            next_command="folith schema --json")
    return number


def _project_or_error(core: Any, project_ref: Any) -> Dict[str, Any]:
    label = str(project_ref or "").strip()
    if not label:
        raise _fail(
            "invalid_arguments", "必须通过 --project 指定项目 ID（也接受项目名称）。",
            hint="用 folith projects list --json 查找项目 ID。",
            next_command="folith projects list --json")
    project: Optional[Dict[str, Any]] = None
    if core.is_system_project_id(label):
        project = core.load_project(core.SYSTEM_PROJECT_ID) or core.system_project_view()
    else:
        project = core.load_project(label)
        if project is None:
            project = core.find_project_by_name(label)
    if project is None:
        raise _fail(
            "project_not_found", f"项目不存在：{label}",
            exit_code=2,
            hint="项目 ID 写错或项目已被删除；用 folith projects list --json 查看真实 ID。",
            next_command="folith projects list --json")
    return project


def _project_direction(core: Any, project: Mapping[str, Any]) -> Dict[str, Any]:
    try:
        direction = core.project_direction(dict(project))
    except Exception:  # noqa: BLE001 - read-only metadata; fall back to stored fields
        direction = {
            "source_lang": str(project.get("source_lang") or ""),
            "target_lang": str(project.get("target_lang") or ""),
            "inferred": False,
        }
    return {
        "source_lang": str(direction.get("source_lang") or ""),
        "target_lang": str(direction.get("target_lang") or ""),
        "inferred": bool(direction.get("inferred")),
    }


def _normalize_lang(value: Any) -> str:
    from folith.textual import normalize_language  # noqa: PLC0415

    return normalize_language(value)


def _source_matches(direction: Mapping[str, Any], source_lang: Any) -> bool:
    wanted = _normalize_lang(source_lang)
    if not wanted:
        return True
    actual = _normalize_lang(direction.get("source_lang"))
    return not actual or actual == wanted


def _direction_matches(direction: Mapping[str, Any], source_lang: Any,
                       target_lang: Any) -> bool:
    if not _source_matches(direction, source_lang):
        return False
    wanted = _normalize_lang(target_lang)
    if not wanted:
        return True
    actual = _normalize_lang(direction.get("target_lang"))
    return not actual or actual == wanted


def _project_meta(project: Mapping[str, Any],
                  direction: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "project_id": str(project.get("project_id") or ""),
        "project_name": str(project.get("name") or ""),
        "is_system": bool(project.get("is_system")),
        "direction": dict(direction),
    }


def _term_row(entry: Mapping[str, Any], origin: Mapping[str, Any]) -> Dict[str, Any]:
    source = str(entry.get("source") or "")
    target = str(entry.get("preferred") or entry.get("target") or "")
    status = str(entry.get("status") or "provisional").strip().lower()
    behavior = str(entry.get("behavior") or "translate").strip().lower()
    confidence = entry.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        confidence = None
    return {
        "id": str(entry.get("id") or ""),
        "source": source,
        "source_aliases": [str(item) for item in entry.get("source_aliases") or []],
        "target": target,
        "preferred": target,
        "proposed_target": str(entry.get("proposed_target") or target),
        "forbidden": [str(item) for item in entry.get("forbidden") or []],
        "behavior": behavior,
        "behavior_label": TERM_BEHAVIOR_LABELS.get(behavior, behavior),
        "status": status,
        "status_label": TERM_STATUS_LABELS.get(status, status),
        "approved": status == "locked",
        "locked": status == "locked",
        "domain": str(entry.get("domain") or ""),
        "scope": str(entry.get("scope") or ""),
        "note": str(entry.get("note") or ""),
        "confidence": confidence,
        "occurrences": [int(item) for item in entry.get("occurrences") or []
                        if isinstance(item, int) and not isinstance(item, bool)],
        "evidence": [dict(item) for item in entry.get("evidence") or []
                     if isinstance(item, Mapping)],
        "origin": {
            "how": str(origin.get("how") or ""),
            "job_id": str(origin.get("job_id") or ""),
            "job_name": str(origin.get("job_name") or ""),
            "at": str(origin.get("at") or ""),
        },
    }


def _term_matches(row: Mapping[str, Any], needle: str) -> bool:
    if not needle:
        return True
    haystack = " ".join([
        str(row.get("id") or ""),
        str(row.get("source") or ""),
        " ".join(row.get("source_aliases") or []),
        str(row.get("target") or ""),
        str(row.get("proposed_target") or ""),
        str(row.get("domain") or ""),
        str(row.get("note") or ""),
        str(row.get("status") or ""),
        " ".join(row.get("forbidden") or []),
    ]).casefold()
    return needle in haystack


def glossary_list_view(
    data_dir: Path,
    *,
    project: Any,
    query: Any = None,
    source_lang: Any = None,
    target_lang: Any = None,
    limit: Any = None,
) -> Dict[str, Any]:
    """Read project-level glossary entries without writing any asset."""
    from folith.application.inspection import pin_data_dir  # noqa: PLC0415

    pin_data_dir(data_dir)
    core = _core()
    record = _project_or_error(core, project)
    direction = _project_direction(core, record)
    query_text = str(query or "").strip()
    needle = query_text.casefold()
    limit_value = _resolve_limit(limit, DEFAULT_GLOSSARY_LIMIT)
    if not _direction_matches(direction, source_lang, target_lang):
        rows: List[Dict[str, Any]] = []
    else:
        origins = record.get("term_origins") or {}
        rows = []
        for entry in record.get("glossary") or []:
            if not isinstance(entry, Mapping):
                continue
            key = str(entry.get("source") or "").strip().casefold()
            origin = origins.get(key) if isinstance(origins, Mapping) else {}
            row = _term_row(entry, origin if isinstance(origin, Mapping) else {})
            if _term_matches(row, needle):
                rows.append(row)
        rows.sort(key=lambda row: (row["source"].casefold(), row["id"]))
    total = len(rows)
    selected = rows[:limit_value]
    return {
        "action": "list",
        **_project_meta(record, direction),
        "query": query_text,
        "source_lang": str(source_lang or ""),
        "target_lang": str(target_lang or ""),
        "limit": limit_value,
        "total": total,
        "count": len(selected),
        "truncated": total > len(selected),
        "entries": selected,
        "terms": selected,
    }


def tm_search_view(
    data_dir: Path,
    *,
    project: Any,
    query: Any = None,
    direction: Any = "source",
    sort: Any = "relevance",
    source_lang: Any = None,
    target_lang: Any = None,
    limit: Any = None,
) -> Dict[str, Any]:
    """Search one project's reviewed TM with the workbench concordance engine."""
    from folith import concordance  # noqa: PLC0415
    from folith.application.inspection import pin_data_dir  # noqa: PLC0415

    pin_data_dir(data_dir)
    core = _core()
    record = _project_or_error(core, project)
    project_direction = _project_direction(core, record)
    query_text = str(query or "").strip()
    side = str(direction or "source").strip().lower()
    if side not in ("source", "target", "both"):
        raise _fail(
            "invalid_arguments", f"未知检索方向：{direction!r}。",
            hint="可选 source（检索原文）/ target（检索译文）/ both。",
            next_command="folith schema tm --json")
    sort_by = str(sort or "relevance").strip().lower()
    if sort_by not in ("relevance", "time"):
        raise _fail(
            "invalid_arguments", f"未知排序方式：{sort!r}。",
            hint="可选 relevance（按相关度）/ time（按时间）。",
            next_command="folith schema tm --json")
    limit_value = _resolve_limit(limit, DEFAULT_TM_LIMIT)
    target_value = str(target_lang or "").strip()

    if not _source_matches(project_direction, source_lang):
        items: List[Dict[str, Any]] = []
        total = 0
        warnings: List[str] = []
    elif side == "both":
        rows: List[Dict[str, Any]] = []
        seen: set[Tuple[Any, ...]] = set()
        warnings = []
        for one_side in ("source", "target"):
            report = concordance.search_concordance_report(
                query_text, direction=one_side,
                project_id=record["project_id"],
                target_lang=target_value or None,
                sort_by=sort_by, limit=max(concordance_limit(limit_value),
                                           limit_value))
            for warning in report.warnings:
                if warning not in warnings:
                    warnings.append(str(warning))
            for item in report.items:
                row = item.as_dict()
                key = (row.get("origin_type"), row.get("origin"),
                       row.get("source"), row.get("target"),
                       row.get("updated_at"), row.get("review_status"))
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
        rows.sort(key=lambda row: (
            -float(row.get("score") or 0.0),
            str(row.get("source") or ""),
            str(row.get("target") or ""),
        ))
        if not query_text:
            warnings.append(_EMPTY_TM_QUERY)
        selected = rows[:limit_value]
        return {
            "action": "search",
            **_project_meta(record, project_direction),
            "query": query_text,
            "direction": side,
            "sort": sort_by,
            "source_lang": str(source_lang or ""),
            "target_lang": target_value,
            "limit": limit_value,
            "total": int(len(rows)),
            "count": len(selected),
            "truncated": int(len(rows)) > len(selected),
            "results": selected,
            "items": selected,
            "warnings": warnings,
            "project_direction": dict(project_direction),
        }
    else:
        report = concordance.search_concordance_report(
            query_text, direction=side,
            project_id=record["project_id"],
            target_lang=target_value or None,
            sort_by=sort_by, limit=limit_value)
        items = [item.as_dict() for item in report.items]
        total = int(report.total)
        warnings = [str(warning) for warning in report.warnings]
        if not query_text:
            warnings.append(_EMPTY_TM_QUERY)
    return {
        "action": "search",
        **_project_meta(record, project_direction),
        "query": query_text,
        "direction": side,
        "sort": sort_by,
        "source_lang": str(source_lang or ""),
        "target_lang": target_value,
        "limit": limit_value,
        "total": total,
        "count": len(items),
        "truncated": total > len(items),
        "results": items,
        "items": items,
        "warnings": warnings,
        "project_direction": dict(project_direction),
    }


def concordance_limit(limit_value: int) -> int:
    """Upper bound for one side of a ``--direction both`` search."""
    return max(int(limit_value), DEFAULT_TM_LIMIT)


def _style_rule_text(rule: Mapping[str, Any]) -> str:
    return str(rule.get("rule") or rule.get("text") or "").strip()


def style_show_view(
    data_dir: Path,
    *,
    project: Any,
    query: Any = None,
    source_lang: Any = None,
    target_lang: Any = None,
    limit: Any = None,
) -> Dict[str, Any]:
    """Read a project's structured style guide and confirmed style rules."""
    from folith import project as project_core, project_style  # noqa: PLC0415
    from folith.application.inspection import pin_data_dir  # noqa: PLC0415

    pin_data_dir(data_dir)
    core = _core()
    record = _project_or_error(core, project)
    direction = _project_direction(core, record)
    query_text = str(query or "").strip()
    needle = query_text.casefold()
    limit_value = _resolve_limit(limit, DEFAULT_STYLE_LIMIT)
    applicable = _direction_matches(direction, source_lang, target_lang)
    if applicable:
        guide = project_style.normalize_style_guide(record.get("style_guide") or {})
        rules = [dict(rule) for rule in record.get("style_rules") or []
                 if isinstance(rule, Mapping)]
    else:
        guide = project_style.empty_style_guide()
        rules = []
    total_rules = len(rules)
    confirmed_text = "；".join(
        _style_rule_text(rule) for rule in rules if _style_rule_text(rule) and not rule.get("disabled"))
    effective_rules = project_style.bounded_style_rules(
        confirmed_text, project_core.active_style_guide({**record, "style_guide": guide}))
    if needle:
        rules = [
            rule for rule in rules
            if needle in " ".join(str(value) for value in rule.values()).casefold()
            or needle in _style_rule_text(rule).casefold()
        ]
    total = len(rules)
    selected = rules[:limit_value]
    return {
        "action": "show",
        **_project_meta(record, direction),
        "applicable": bool(applicable),
        "query": query_text,
        "source_lang": str(source_lang or ""),
        "target_lang": str(target_lang or ""),
        "limit": limit_value,
        "total": total,
        "count": len(selected),
        "truncated": total > len(selected),
        "style_guide": guide,
        "guide": guide,
        "style_rules": selected,
        "rules": selected,
        "style_rule_count": total_rules,
        "effective_rules": effective_rules,
    }


def query_view(command: str, data_dir: Path, ns: Any) -> Dict[str, Any]:
    """Dispatch one parsed project-query namespace to its read-only view."""
    project = getattr(ns, "project", None)
    query = getattr(ns, "query", None)
    source_lang = getattr(ns, "source_lang", None)
    target_lang = getattr(ns, "target_lang", None)
    limit = getattr(ns, "limit", None)
    if command == "glossary":
        from folith.application import operations as _operations  # noqa: PLC0415

        return _operations.lookup_project_terms(
            data_dir, project=project, query=query,
            source_lang=source_lang, target_lang=target_lang, limit=limit,
            source=_operations.SOURCE_CLI)
    if command == "tm":
        from folith.application import operations as _operations  # noqa: PLC0415

        return _operations.lookup_project_tm(
            data_dir, project=project, query=query,
            direction=getattr(ns, "direction", "source"),
            sort=getattr(ns, "sort", "relevance"),
            source_lang=source_lang, target_lang=target_lang, limit=limit,
            source=_operations.SOURCE_CLI)
    if command == "style":
        return style_show_view(
            data_dir, project=project, query=query,
            source_lang=source_lang, target_lang=target_lang, limit=limit)
    raise _fail(
        "command_not_available", f"未知项目查询命令：{command}",
        hint="可用 folith schema --json 查看命令。",
        next_command="folith schema --json")
