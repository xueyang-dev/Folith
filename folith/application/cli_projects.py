"""Read-only CLI project lookup and ownership projection (#1052).

``folith projects list`` answers "which real project IDs exist, what are their
names, and which tasks belong to them?" without creating or migrating any
project record.  ``folith projects show PROJECT`` returns the same ownership
information for one project and uses the stable ``project_not_found`` error
when the ID does not exist (or was deleted), matching ``folith run --project``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from folith.application.cli_run import CliCommandError
from folith.application.inspection import list_jobs_view, pin_data_dir


def _fail(code: str, message: str, **kw: Any) -> CliCommandError:
    return CliCommandError(code, message, **kw)


def _core():
    import core  # noqa: PLC0415

    return core


def project_not_found(project_id: Any) -> CliCommandError:
    raw = str(project_id or "").strip()
    return _fail(
        "project_not_found",
        f"项目不存在或已删除：{raw}",
        hint="用 folith projects list --json 查看真实项目 ID；省略 --project 表示未分类。",
        next_command="folith projects list --json",
        exit_code=2,
    )


def _project_view(project: Mapping[str, Any], jobs: List[Dict[str, Any]],
                  core: Any) -> Dict[str, Any]:
    summary = dict(core.project_memory_view(dict(project)))
    summary.update({
        "archived": bool(str(project.get("archived_at") or "").strip()),
        "job_count": len(jobs),
        "job_ids": [str(job.get("job_id") or "") for job in jobs],
        "jobs": jobs,
    })
    return summary


def _jobs_for_projects(data_dir: Path, core: Any) -> Dict[str, List[Dict[str, Any]]]:
    """Group the canonical job summaries by their resolved project ID."""
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for job in list_jobs_view(data_dir):
        key = str(core.resolved_project_id({"project_id": job.get("project_id")}))
        grouped.setdefault(key, []).append(job)
    return grouped


def _projects(core: Any) -> List[Dict[str, Any]]:
    from folith import project as project_model  # noqa: PLC0415

    projects = list(core.list_projects())
    if not any(project_model.is_system_project(project) for project in projects):
        # Read-only projection: the system workspace exists as a real container
        # even before its record is written to disk, just like projects_overview.
        projects = [core.system_project_view(), *projects]
    return projects


def projects_view(action: str, project_id: Optional[str], data_dir: Path) -> Dict[str, Any]:
    """List real projects or show one project with the tasks owned by it."""
    resolved = pin_data_dir(data_dir)
    core = _core()
    grouped = _jobs_for_projects(resolved, core)
    if action == "show":
        raw = str(project_id or "").strip()
        if not raw:
            raise _fail(
                "invalid_arguments",
                "projects show 需要项目 ID。",
                hint="用 folith projects list --json 查看真实项目 ID。",
                next_command="folith projects list --json",
                exit_code=2,
            )
        from folith import project as project_model  # noqa: PLC0415

        if project_model.is_system_project_id(raw):
            project = core.system_project_view()
        else:
            project = core.load_project(raw)
        if project is None:
            raise project_not_found(raw)
        summary = _project_view(project, grouped.get(str(project["project_id"]), []), core)
        return {
            "action": "show",
            "count": 1,
            "projects": [summary],
            "project": summary,
            **summary,
        }
    summaries = [
        _project_view(project, grouped.get(str(project.get("project_id") or ""), []), core)
        for project in _projects(core)
    ]
    return {"action": "list", "count": len(summaries), "projects": summaries}


def create_project_view(data_dir: Path, *, name: Any,
                        source_lang: Any = "", target_lang: Any = "",
                        preview: bool = False) -> Dict[str, Any]:
    """Create (or preview creating) one project with explicit language direction."""
    pin_data_dir(data_dir)
    core = _core()
    cleaned_name = str(name or "").strip()
    source = str(source_lang or "").strip()
    target = str(target_lang or "").strip()
    missing = [flag for flag, value in (
        ("--name", cleaned_name),
        ("--source", source),
        ("--target", target),
    ) if not value]
    if missing:
        raise _fail(
            "invalid_arguments",
            "projects create 缺少必填参数：" + "、".join(missing) + "。",
            hint=("用法：folith projects create --name <名称> --source <原文语言> "
                  "--target <目标语言> [--preview] --json"),
            next_command="folith schema projects --json",
            exit_code=2,
        )
    source = _project_language("--source", "原文语言", source)
    target = _project_language("--target", "目标语言", target)
    if source == target:
        options = " / ".join(
            saved for saved, _english, _code in _languages().SOURCE_LANGUAGES)
        raise _fail(
            "invalid_arguments",
            f"原文语言与目标语言相同（{source}），未创建项目。",
            hint=f"请为 --source 与 --target 指定不同的语言。可用写法：{options}。",
            next_command="folith schema projects --json",
            exit_code=2,
        )
    existing = core.find_project_by_name(cleaned_name)
    if existing is not None:
        raise _project_exists_error(existing, cleaned_name)
    try:
        cleaned_name = core.validate_project_name(cleaned_name)
    except ValueError as exc:
        raise _fail(
            "invalid_arguments", str(exc),
            hint="项目名称必须非空、不超过长度上限，且不能使用系统工作区名称。",
            next_command="folith schema projects --json",
            exit_code=2,
        ) from exc
    from folith import project as project_model  # noqa: PLC0415

    if preview:
        project = project_model.empty_project(
            project_model.new_project_id(), cleaned_name)
        project["source_lang"] = source
        project["target_lang"] = target
        summary = _project_view(project, [], core)
        summary["project_id"] = None
        created = False
    else:
        try:
            project = core.create_project(
                cleaned_name, source_lang=source, target_lang=target)
        except ValueError as exc:
            existing = core.find_project_by_name(cleaned_name)
            if existing is not None:
                raise _project_exists_error(existing, cleaned_name) from exc
            raise _fail(
                "invalid_arguments", str(exc),
                hint="请检查项目名称与语言方向。",
                next_command="folith schema projects --json",
                exit_code=2,
            ) from exc
        summary = _project_view(project, [], core)
        created = True
    return {
        "action": "create",
        "created": created,
        "dry_run": bool(preview),
        "count": 1,
        "projects": [summary],
        "project": summary,
        **summary,
    }


def _languages():
    from folith import source_languages  # noqa: PLC0415

    return source_languages


def _project_language(flag: str, label: str, value: str) -> str:
    languages = _languages()
    matched = languages.match(value)
    if not matched:
        options = " / ".join(
            saved for saved, _english, _code in languages.SOURCE_LANGUAGES)
        raise _fail(
            "invalid_arguments",
            f"未知{label}：{value or '（空）'}。可用写法：{options}。",
            hint=f"{flag} 可用写法：{options}。",
            next_command="folith schema projects --json",
            exit_code=2,
        )
    return matched


def _project_exists_error(existing: Mapping[str, Any],
                          cleaned_name: str) -> CliCommandError:
    existing_id = str(existing.get("project_id") or "")
    return _fail(
        "project_exists",
        f"已存在同名项目「{existing.get('name') or cleaned_name}」"
        f"（项目 ID：{existing_id}），未创建新项目。",
        hint=f"现有项目 ID：{existing_id}；用 folith projects show {existing_id} --json 查看。",
        next_command=f"folith projects show {existing_id} --json",
        exit_code=2,
        details={"existing_project_id": existing_id, "project_id": existing_id},
        extra={"existing_project_id": existing_id},
    )
