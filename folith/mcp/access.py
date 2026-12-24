"""Single permission gate for MCP access (#487).

Every MCP tool call must pass through :func:`authorize_tool` (or the
:func:`guarded_tool_call` wrapper, which also routes data through
:mod:`folith.mcp.sanitize`) before reading any task/project data.  The rules:

* ``<data_dir>/mcp_access.json`` holds ``enabled``, ``project_ids``,
  ``allow_suggestions`` and ``export_dir``.  A missing, unreadable, malformed
  file or any missing/wrongly-typed field is closed.  It is read on every call,
  so switching it off takes effect immediately.
* Privacy Mode (``privacy_mode.is_enabled()``) always refuses and explains why.
* A task's owning project is resolved before judging; tasks without a real,
  allowed, existing project (including the system «未分类» workspace) are
  denied.  Unauthorized and nonexistent projects/tasks share the same message
  and never reveal a project name.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from folith import i18n
from folith import privacy_mode
from folith import project as project_model
from folith.engine.credential_file import write_credential_json
from folith.job_ids import is_valid_job_id, normalize_job_id

from . import sanitize

ACCESS_FILENAME = "mcp_access.json"
REQUIRED_FIELDS = ("enabled", "project_ids", "allow_suggestions", "export_dir")

ERROR_DISABLED = "access_disabled"
ERROR_PRIVACY = "privacy_mode"
ERROR_PROJECT = "project_denied"
ERROR_TASK = "task_denied"
ERROR_JOB_NOT_FOUND = "job_not_found"
ERROR_SUGGESTIONS = "suggestions_disabled"
ERROR_EXPORT = "export_disabled"

_DISABLED_MESSAGE = "AI Agent 访问未开启或配置无效。"
_PRIVACY_MESSAGE = "隐私模式已开启，已拒绝 AI Agent 访问；请先关闭隐私模式。"
_PROJECT_MESSAGE = "项目不存在或未授权访问。"
_TASK_MESSAGE = "任务不存在或未授权访问。"
_SUGGESTIONS_MESSAGE = "AI Agent 提交修改建议未开启。"
_EXPORT_MESSAGE = "AI Agent 导出文件夹未设置。"


class AccessConfigError(ValueError):
    """The saved access settings are invalid and were not written."""

    def __init__(self, message: str, *, code: str = "invalid_access_config") -> None:
        super().__init__(str(message))
        self.code = str(code)
        self.message = str(message)


class AccessDenied(RuntimeError):
    """A tool call was refused by the central MCP permission gate."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(str(message))
        self.code = str(code)
        self.message = str(message)

    def as_error(self) -> dict[str, str]:
        """The only error shape returned across the Agent boundary."""
        return {"code": self.code, "message": self.message}


@dataclass(frozen=True)
class AccessConfig:
    """One snapshot of ``mcp_access.json``; closed by default."""

    enabled: bool = False
    project_ids: tuple[str, ...] = ()
    allow_suggestions: bool = False
    export_dir: str = ""

    @classmethod
    def closed(cls) -> "AccessConfig":
        return cls()

    @property
    def export_directory(self) -> Path | None:
        text = str(self.export_dir or "").strip()
        return Path(text).expanduser() if text else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "project_ids": list(self.project_ids),
            "allow_suggestions": bool(self.allow_suggestions),
            "export_dir": str(self.export_dir or ""),
        }


@dataclass(frozen=True)
class AccessGrant:
    """Authorized context handed to a tool handler."""

    config: AccessConfig
    project_id: str = ""
    task_id: str = ""

    @property
    def project_ids(self) -> tuple[str, ...]:
        return tuple(self.config.project_ids)

    @property
    def allow_suggestions(self) -> bool:
        return bool(self.config.allow_suggestions)

    @property
    def export_dir(self) -> str:
        return str(self.config.export_dir or "")


def _data_dir(data_dir: str | Path) -> Path:
    return Path(data_dir).expanduser()


def _access_path(data_dir: str | Path) -> Path:
    return _data_dir(data_dir) / ACCESS_FILENAME


def _parse_config(raw: Any) -> AccessConfig:
    if not isinstance(raw, Mapping):
        return AccessConfig.closed()
    if any(field not in raw for field in REQUIRED_FIELDS):
        return AccessConfig.closed()
    enabled = raw.get("enabled")
    allow_suggestions = raw.get("allow_suggestions")
    export_dir = raw.get("export_dir")
    project_ids = raw.get("project_ids")
    if type(enabled) is not bool or type(allow_suggestions) is not bool:
        return AccessConfig.closed()
    if not isinstance(export_dir, str):
        return AccessConfig.closed()
    if not isinstance(project_ids, list):
        return AccessConfig.closed()
    cleaned_ids: list[str] = []
    for item in project_ids:
        if not isinstance(item, str) or not item.strip():
            return AccessConfig.closed()
        cleaned_ids.append(project_model.canonical_project_id(item.strip()))
    return AccessConfig(
        enabled=bool(enabled),
        project_ids=tuple(dict.fromkeys(cleaned_ids)),
        allow_suggestions=bool(allow_suggestions),
        export_dir=export_dir.strip(),
    )


def load_access(data_dir: str | Path) -> AccessConfig:
    """Read ``mcp_access.json`` fresh; fail closed on any problem."""
    path = _access_path(data_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError, TypeError):
        return AccessConfig.closed()
    return _parse_config(raw)


def export_dir_problem(data_dir: str | Path, export_dir: Any) -> str:
    """Return a reason when *export_dir* overlaps the Folith data directory.

    Both paths are compared after resolving symlinks and ``..`` components.
    The export folder must stay completely outside the data directory (it may
    not be the data directory itself, a descendant, or an ancestor).
    """
    text = str(export_dir or "").strip()
    if not text:
        return ""
    try:
        data_real = Path(data_dir).expanduser().resolve()
        export_real = Path(text).expanduser().resolve()
    except (OSError, RuntimeError):
        return i18n.tr("导出文件夹路径无法解析，请重新选择。")
    if (export_real == data_real or export_real.is_relative_to(data_real)
            or data_real.is_relative_to(export_real)):
        return i18n.tr("导出文件夹不能是 Folith 数据目录本身、不能位于数据目录内，"
                       "也不能是数据目录的上级。")
    return ""


def save_access(data_dir: str | Path, config: AccessConfig | Mapping[str, Any]) -> AccessConfig:
    """Persist a complete access config atomically (used by settings later)."""
    if isinstance(config, AccessConfig):
        parsed = AccessConfig(
            enabled=bool(config.enabled),
            project_ids=tuple(str(item).strip() for item in config.project_ids
                              if str(item).strip()),
            allow_suggestions=bool(config.allow_suggestions),
            export_dir=str(config.export_dir or "").strip(),
        )
    else:
        parsed = _parse_config(dict(config or {}))
    problem = export_dir_problem(data_dir, parsed.export_dir)
    if problem:
        raise AccessConfigError(problem, code="invalid_export_dir")
    path = _access_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_credential_json(path, parsed.to_dict())
    return parsed


_PRIVACY_UNREADABLE = object()


def _read_privacy_file(path: Path) -> Any:
    """Return None (missing), bool (valid enabled), or unreadable sentinel."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, TypeError):
        return _PRIVACY_UNREADABLE
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return _PRIVACY_UNREADABLE
    if not isinstance(data, Mapping) or type(data.get("enabled")) is not bool:
        return _PRIVACY_UNREADABLE
    return bool(data["enabled"])


def _privacy_enabled(data_dir: Path) -> bool:
    """Fail closed when a privacy file exists but cannot be understood.

    A missing file is the normal disabled state.  Every existing config is
    validated strictly here (not through privacy_mode's tolerant reader):
    invalid JSON/shape/types or read errors refuse MCP access.
    """
    paths = [Path(data_dir) / privacy_mode.PRIVACY_CONFIG_FILE]
    try:
        core_path = Path(privacy_mode._config_path())
        if all(str(core_path) != str(path) for path in paths):
            paths.append(core_path)
    except Exception:  # noqa: BLE001 - explicit data_dir still checked below
        pass
    enabled = False
    for path in paths:
        state = _read_privacy_file(path)
        if state is _PRIVACY_UNREADABLE:
            return True
        if state is True:
            enabled = True
    override = getattr(privacy_mode, "_OVERRIDE", None)
    if override is True:
        return True
    # A temporary False can never clear a persisted "enabled"; the in-memory
    # value may only tighten the check.
    return enabled


def _safe_project_id(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text or ".." in text or "/" in text or "\\" in text:
        return ""
    if project_model.is_system_project_id(text):
        return ""
    canonical = project_model.canonical_project_id(text)
    if not canonical or project_model.is_system_project_id(canonical):
        return ""
    return canonical


def _safe_task_id(value: Any) -> str:
    text = normalize_job_id(value)
    return text if is_valid_job_id(text) else ""


def _task_project_id(state: Mapping[str, Any]) -> str:
    if "project_id" not in state:
        return ""
    value = state.get("project_id")
    if value is None or not str(value).strip():
        return ""
    return _safe_project_id(project_model.canonical_project_id(value))


def _load_task_state(data_dir: Path, job_id: str) -> Mapping[str, Any] | None:
    if not job_id:
        return None
    try:
        from folith.storage import job_repository  # noqa: PLC0415

        state = job_repository.load_job_state_view(
            job_id, output_dir=data_dir, include_layout=False)
    except Exception:  # noqa: BLE001 - missing/corrupt task is indistinguishable
        return None
    return state if isinstance(state, Mapping) else None


def _project_exists(data_dir: Path, project_id: str) -> bool:
    if not project_id or project_model.is_system_project_id(project_id):
        return False
    try:
        return project_model.load_project(data_dir, project_id) is not None
    except Exception:  # noqa: BLE001 - unreadable project => treated missing
        return False


def _deny_privacy(data_dir: Path) -> None:
    if _privacy_enabled(data_dir):
        raise AccessDenied(ERROR_PRIVACY, _PRIVACY_MESSAGE)


def _enabled_config(data_dir: str | Path) -> AccessConfig:
    base = _data_dir(data_dir)
    _deny_privacy(base)
    config = load_access(base)
    if not config.enabled:
        raise AccessDenied(ERROR_DISABLED, _DISABLED_MESSAGE)
    return config


def _check_project_allowed(config: AccessConfig, data_dir: Path,
                           project_id: str) -> str:
    safe = _safe_project_id(project_id)
    if not safe or safe not in config.project_ids:
        return ""
    if not _project_exists(data_dir, safe):
        return ""
    return safe


def authorize_project(data_dir: str | Path, project_id: Any, *,
                      require_suggestions: bool = False,
                      require_export: bool = False) -> AccessGrant:
    """Authorize access to one real, allowed and existing project."""
    base = _data_dir(data_dir)
    config = _enabled_config(base)
    safe = _check_project_allowed(config, base, str(project_id or ""))
    if not safe:
        raise AccessDenied(ERROR_PROJECT, _PROJECT_MESSAGE)
    if require_suggestions and not config.allow_suggestions:
        raise AccessDenied(ERROR_SUGGESTIONS, _SUGGESTIONS_MESSAGE)
    if require_export and not config.export_dir:
        raise AccessDenied(ERROR_EXPORT, _EXPORT_MESSAGE)
    return AccessGrant(config=config, project_id=safe)


def authorize_task(data_dir: str | Path, task_id: Any, *,
                   require_suggestions: bool = False,
                   require_export: bool = False) -> AccessGrant:
    """Authorize one task after resolving its owning project.

    Missing tasks, unclassified tasks, tasks under unauthorized/deleted
    projects and malformed ids all receive the same sentence.
    """
    if not is_valid_job_id(task_id):
        raise AccessDenied(ERROR_JOB_NOT_FOUND, _TASK_MESSAGE)
    base = _data_dir(data_dir)
    config = _enabled_config(base)
    job_id = _safe_task_id(task_id)
    state = _load_task_state(base, job_id) if job_id else None
    if state is None:
        raise AccessDenied(ERROR_TASK, _TASK_MESSAGE)
    project_id = _task_project_id(state)
    safe = _check_project_allowed(config, base, project_id)
    if not safe:
        raise AccessDenied(ERROR_TASK, _TASK_MESSAGE)
    if require_suggestions and not config.allow_suggestions:
        raise AccessDenied(ERROR_SUGGESTIONS, _SUGGESTIONS_MESSAGE)
    if require_export and not config.export_dir:
        raise AccessDenied(ERROR_EXPORT, _EXPORT_MESSAGE)
    return AccessGrant(config=config, project_id=safe, task_id=job_id)


def authorize_tool(data_dir: str | Path, *, project_id: Any = None,
                   task_id: Any = None, require_suggestions: bool = False,
                   require_export: bool = False) -> AccessGrant:
    """Central permission decision for one MCP tool call.

    ``project_id=None``/``task_id=None`` means a library-level call (no target)
    that still requires the global switch on and Privacy Mode off; the handler
    must then filter with :func:`visible_project_ids`.  Passing an explicit
    empty id is treated as an invalid target, not "all projects".
    """
    if task_id is not None and not is_valid_job_id(task_id):
        raise AccessDenied(ERROR_JOB_NOT_FOUND, _TASK_MESSAGE)
    base = _data_dir(data_dir)
    config = _enabled_config(base)
    target_project = ""
    target_task = ""
    if task_id is not None:
        job_id = _safe_task_id(task_id)
        state = _load_task_state(base, job_id) if job_id else None
        if state is None:
            raise AccessDenied(ERROR_TASK, _TASK_MESSAGE)
        resolved = _task_project_id(state)
        if project_id is not None:
            requested = _safe_project_id(project_id)
            if not requested or requested != resolved:
                raise AccessDenied(ERROR_TASK, _TASK_MESSAGE)
        if not _check_project_allowed(config, base, resolved):
            raise AccessDenied(ERROR_TASK, _TASK_MESSAGE)
        target_project = resolved
        target_task = job_id
    elif project_id is not None:
        safe = _check_project_allowed(config, base, str(project_id))
        if not safe:
            raise AccessDenied(ERROR_PROJECT, _PROJECT_MESSAGE)
        target_project = safe
    if require_suggestions and not config.allow_suggestions:
        raise AccessDenied(ERROR_SUGGESTIONS, _SUGGESTIONS_MESSAGE)
    if require_export and not config.export_dir:
        raise AccessDenied(ERROR_EXPORT, _EXPORT_MESSAGE)
    return AccessGrant(config=config, project_id=target_project,
                       task_id=target_task)


def visible_project_ids(data_dir: str | Path) -> tuple[str, ...]:
    """Existing projects this Agent may see, or empty when access is closed."""
    base = _data_dir(data_dir)
    if _privacy_enabled(base):
        return ()
    config = load_access(base)
    if not config.enabled:
        return ()
    return tuple(project_id for project_id in config.project_ids
                 if _safe_project_id(project_id) == project_id
                 and _project_exists(base, project_id))


def can_access_project(data_dir: str | Path, project_id: Any) -> bool:
    try:
        authorize_project(data_dir, project_id)
    except AccessDenied:
        return False
    return True


def can_access_task(data_dir: str | Path, task_id: Any) -> bool:
    try:
        authorize_task(data_dir, task_id)
    except AccessDenied:
        return False
    return True


def _denied_result(exc: AccessDenied) -> dict[str, Any]:
    # No result/content/data: refusing a call never returns any body.
    return {"ok": False, "error": exc.as_error()}


def guarded_tool_call(data_dir: str | Path, handler, *,
                      project_id: Any = None, task_id: Any = None,
                      require_suggestions: bool = False,
                      require_export: bool = False,
                      extra_secrets: Any = ()) -> dict[str, Any]:
    """Run one tool handler through both the access gate and sanitizer.

    All MCP tools must be invoked through this wrapper (or the equivalent
    authorize-then-sanitize pair).  Refusals carry no body; successful results
    and errors are sanitized before returning.
    """
    base = _data_dir(data_dir)

    def authorize() -> AccessGrant:
        return authorize_tool(
            base, project_id=project_id, task_id=task_id,
            require_suggestions=require_suggestions,
            require_export=require_export)

    try:
        grant = authorize()
    except AccessDenied as exc:
        return _denied_result(exc)
    try:
        result = handler(grant)
    except Exception as exc:  # noqa: BLE001 - sanitized error crosses boundary
        try:
            authorize()
        except AccessDenied as denied:
            return _denied_result(denied)
        return {
            "ok": False,
            "error": sanitize.sanitize_error(
                base, exc, task_id=task_id, extra_secrets=extra_secrets),
        }
    # The user may switch access off while the handler is running: check again
    # right before anything (including the handler's result) crosses the boundary.
    try:
        authorize()
    except AccessDenied as exc:
        return _denied_result(exc)
    return {
        "ok": True,
        "result": sanitize.sanitize_output(
            base, result, task_id=task_id, extra_secrets=extra_secrets),
    }


__all__ = [
    "ACCESS_FILENAME",
    "AccessConfig",
    "AccessConfigError",
    "AccessDenied",
    "AccessGrant",
    "ERROR_DISABLED",
    "ERROR_EXPORT",
    "ERROR_JOB_NOT_FOUND",
    "ERROR_PRIVACY",
    "ERROR_PROJECT",
    "ERROR_SUGGESTIONS",
    "ERROR_TASK",
    "REQUIRED_FIELDS",
    "authorize_project",
    "authorize_task",
    "authorize_tool",
    "can_access_project",
    "can_access_task",
    "export_dir_problem",
    "guarded_tool_call",
    "load_access",
    "save_access",
    "visible_project_ids",
]
