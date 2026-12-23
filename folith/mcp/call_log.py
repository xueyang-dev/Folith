"""Bounded, append-only MCP access log (#487, B5).

Every MCP tool call appends one compact JSON line to
``<data_dir>/mcp_calls.jsonl``.  A line contains only metadata:

* timestamp (UTC ISO),
* client name and version,
* tool name,
* project and task ID (when known),
* returned result count,
* safe result code (``ok`` / an access denial code / an error code).

Tool arguments, source or translated text, query terms, result bodies, paths
and exception messages are never written.  The active log is bounded with one
rotated sibling (``mcp_calls.jsonl.1``); each file stays below
``MAX_CALL_LOG_BYTES`` and :func:`read_calls` reads both.

The module also owns the call boundary used by tools:

* :func:`logged_guarded_tool_call` runs a tool through
  :func:`folith.mcp.access.guarded_tool_call` and records success, denial and
  error outcomes;
* when the log is unwritable, write/export-style tools are refused before their
  handler runs, while read tools keep working and report the logging failure
  on stderr with a fixed message that carries no arguments or content.

Writing uses the shared cross-process advisory lock (`store_lock`), so two
MCP server processes can append concurrently without torn or interleaved lines.
Reading is strictly read-only: it never opens a task state, lock or log for
writing, and never creates a file.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from folith import operation_log as _operation_log
from folith import store_lock
from folith.mcp import access, sanitize
from folith.mcp import protocol as _protocol

CALL_LOG_FILENAME = "mcp_calls.jsonl"
CALL_LOG_BACKUP_FILENAME = "mcp_calls.jsonl.1"
CALL_LOG_VERSION = 1
MAX_CALL_LOG_BYTES = 1024 * 1024
CALL_LOG_LOCK_RELATIVE = ".locks/mcp_calls.lock"

RESULT_OK = "ok"
RESULT_DENIED = "denied"
RESULT_ERROR = "error"

CALL_LOG_UNAVAILABLE_CODE = "call_log_unavailable"
CALL_LOG_UNAVAILABLE_MESSAGE = "访问记录不可写，已拒绝执行写入或导出操作。"
CALL_LOG_STDERR_MESSAGE = "[folith.mcp] 访问记录不可写；本次调用未记录。\n"
CALL_LOG_WARNING_MESSAGE = "已执行，但这次没有记录。"

_MAX_CLIENT_NAME = 80
_MAX_CLIENT_VERSION = 40
_MAX_TOOL = 80
_MAX_ID = 128
_MAX_RESULT_CODE = 48

_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_READ_TOOL_PREFIXES = (
    "list_", "get_", "read_", "lookup_", "search_",
)


class CallLogWriteError(RuntimeError):
    """The call log could not be appended.

    The message is intentionally fixed and carries no path, argument or text.
    """


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _resolve_data_dir(data_dir: str | os.PathLike[str] | None = None) -> Path:
    if data_dir is not None:
        raw = str(data_dir).strip()
        if not raw:
            raise CallLogWriteError(CALL_LOG_UNAVAILABLE_MESSAGE)
        return Path(raw).expanduser()
    env = (os.environ.get("FOLITH_OUTPUT_DIR")
           or os.environ.get("FOLIOTHREAD_OUTPUT_DIR") or "").strip()
    if env:
        return Path(env).expanduser()
    try:
        import core  # noqa: PLC0415

        raw_output = getattr(core, "OUTPUT_DIR", None)
        if raw_output is None or not str(raw_output).strip():
            raise ValueError("missing output dir")
        path = Path(raw_output).expanduser()
        if not path.is_absolute():
            raise ValueError("relative output dir")
        return path
    except CallLogWriteError:
        raise
    except Exception as exc:  # noqa: BLE001 - never write into cwd/outputs
        raise CallLogWriteError(CALL_LOG_UNAVAILABLE_MESSAGE) from exc


def call_log_path(data_dir: str | os.PathLike[str] | None = None) -> Path:
    return _resolve_data_dir(data_dir) / CALL_LOG_FILENAME


def call_log_backup_path(data_dir: str | os.PathLike[str] | None = None) -> Path:
    return _resolve_data_dir(data_dir) / CALL_LOG_BACKUP_FILENAME


def _lock_path(base: Path) -> Path:
    return base / CALL_LOG_LOCK_RELATIVE


def _safe_token(value: Any, *, max_len: int, default: str = "") -> str:
    text = str(value or "").strip()
    if (not text or len(text) > max_len or ".." in text
            or not _SAFE_TOKEN.match(text)):
        return default
    return text


def _safe_code(value: Any) -> str:
    text = str(value or "").strip().lower()
    if (not text or len(text) > _MAX_RESULT_CODE
            or not re.match(r"^[a-z][a-z0-9_]*$", text)):
        return RESULT_ERROR
    return text


def is_mutating_tool(tool: Any) -> bool:
    """Whether a tool name belongs to the write/export refusal class.

    Only explicit read prefixes are treated as safe reads; every unknown or
    future name is write-like by default.
    """
    name = str(tool or "").strip().lower()
    return not name.startswith(_READ_TOOL_PREFIXES)


def _known_log_secrets(base: Path, *, task_id: Any,
                       extra_secrets: Any = ()) -> set[str]:
    try:
        return set(sanitize.collect_secrets(
            base, task_id=task_id, extra_secrets=extra_secrets))
    except Exception:  # noqa: BLE001 - missing secrets only means no match
        return set()


def _safe_identifier(value: Any, known_secrets: set[str]) -> str:
    token = _safe_token(value, max_len=_MAX_ID)
    if not token:
        return ""
    raw = str(value or "").strip()
    for secret in known_secrets:
        if secret and (secret in raw or secret in token):
            return ""
    return token


def _clean_meta_text(base: Path, value: Any, *,
                     task_id: object, max_len: int) -> str:
    text = _CONTROL.sub(" ", str(value or ""))
    text = " ".join(text.split()).strip()
    if not text:
        return ""
    # Log metadata is an error/log-style single string: the dedicated log
    # cleaner may scrub credential shapes and paths.  It never sees params.
    try:
        text = sanitize.sanitize_error_text(
            base, text[:max_len * 2], task_id=task_id)
    except Exception:  # noqa: BLE001 - cleaning must not break logging
        pass
    return _CONTROL.sub(" ", text).strip()[:max_len]


def _client_parts(client: Any = None, *, client_name: Any = None,
                  client_version: Any = None) -> tuple[str, str]:
    name = "" if client_name is None else str(client_name)
    version = "" if client_version is None else str(client_version)
    if isinstance(client, Mapping):
        if not name:
            raw = client.get("name")
            name = str(raw) if raw is not None else ""
        if not version:
            raw = client.get("version")
            version = str(raw) if raw is not None else ""
    elif isinstance(client, (tuple, list)) and len(client) >= 2:
        if not name:
            name = str(client[0] or "")
        if not version:
            version = str(client[1] or "")
    return name, version


def client_info_from_message(message: Any) -> tuple[str, str]:
    """Extract raw ``(name, version)`` from a modern or legacy request."""
    if not isinstance(message, Mapping):
        return "", ""
    params = message.get("params") if "params" in message else message
    if not isinstance(params, Mapping):
        return "", ""
    meta = params.get("_meta")
    info = meta.get(_protocol.META_CLIENT_INFO) if isinstance(meta, Mapping) else None
    if not isinstance(info, Mapping):
        info = params.get("clientInfo")
    if not isinstance(info, Mapping):
        return "", ""
    return (str(info.get("name") or ""), str(info.get("version") or ""))


def _normalize_count(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(default)
    if isinstance(value, int):
        return max(0, value)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return int(default)


def result_count(value: Any) -> int:
    """Number of result rows for the log, without storing any row content."""
    if isinstance(value, Mapping):
        for count_key in ("count", "created_count"):
            explicit = value.get(count_key)
            if (isinstance(explicit, int) and not isinstance(explicit, bool)
                    and explicit >= 0):
                return explicit
        for key in ("items", "entries", "results", "segments", "findings",
                    "projects", "tasks", "jobs", "terms", "rules", "records",
                    "lines", "elements", "rows", "files", "created"):
            item = value.get(key)
            if isinstance(item, (list, tuple)):
                return len(item)
        nested = value.get("result")
        if isinstance(nested, Mapping):
            return result_count(nested)
        return 0
    if isinstance(value, (list, tuple)):
        return len(value)
    return 0


def _normalize_record(raw: Any) -> Optional[dict[str, Any]]:
    if not isinstance(raw, Mapping):
        return None
    timestamp = _CONTROL.sub(" ", str(raw.get("timestamp") or "")).strip()[:64]
    tool = _safe_token(raw.get("tool"), max_len=_MAX_TOOL)
    result_code = _safe_code(raw.get("result_code") or RESULT_ERROR)
    project_id = _safe_token(raw.get("project_id"), max_len=_MAX_ID)
    task_id = _safe_token(raw.get("task_id"), max_len=_MAX_ID)
    client_name = _CONTROL.sub(" ", str(raw.get("client_name") or "")).strip()[: _MAX_CLIENT_NAME]
    client_version = _CONTROL.sub(
        " ", str(raw.get("client_version") or "")).strip()[:_MAX_CLIENT_VERSION]
    return {
        "schema_version": CALL_LOG_VERSION,
        "timestamp": timestamp,
        "client_name": client_name,
        "client_version": client_version,
        "tool": tool,
        "project_id": project_id,
        "task_id": task_id,
        "count": _normalize_count(raw.get("count")),
        "result_code": result_code,
    }


def record_call(data_dir: str | os.PathLike[str] | None = None, *,
                tool: Any, result_code: Any = RESULT_OK,
                count: Any = 0, project_id: Any = "", task_id: Any = "",
                client: Any = None, client_name: Any = None,
                client_version: Any = None, timestamp: Any = "",
                max_bytes: int | None = None,
                timeout: float | None = None,
                extra_secrets: Any = ()) -> dict[str, Any]:
    """Append one metadata-only call record; returns the record written.

    Raises :class:`CallLogWriteError` (fixed message) when the log cannot be
    written; callers decide whether to refuse or continue.
    """
    base = _resolve_data_dir(data_dir)
    task_key = _safe_token(task_id, max_len=_MAX_ID)
    known_secrets = _known_log_secrets(
        base, task_id=task_key, extra_secrets=extra_secrets)
    name_raw, version_raw = _client_parts(
        client, client_name=client_name, client_version=client_version)
    record = {
        "schema_version": CALL_LOG_VERSION,
        "timestamp": (_CONTROL.sub(" ", str(timestamp or "")).strip()[:64]
                      or _now_iso()),
        "client_name": _clean_meta_text(base, name_raw, task_id=task_key,
                                        max_len=_MAX_CLIENT_NAME),
        "client_version": _clean_meta_text(
            base, version_raw, task_id=task_key, max_len=_MAX_CLIENT_VERSION),
        "tool": _safe_token(tool, max_len=_MAX_TOOL),
        "project_id": _safe_identifier(project_id, known_secrets),
        "task_id": _safe_identifier(task_id, known_secrets),
        "count": _normalize_count(count),
        "result_code": _safe_code(result_code),
    }
    line = (json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            + "\n").encode("utf-8")
    limit = MAX_CALL_LOG_BYTES if max_bytes is None else max(1, int(max_bytes))
    try:
        _append_line(base, line, max_bytes=limit, timeout=timeout)
    except CallLogWriteError:
        raise
    except Exception as exc:  # noqa: BLE001 - never leak path/content in error
        raise CallLogWriteError(CALL_LOG_UNAVAILABLE_MESSAGE) from exc
    return record


def _append_line(base: Path, line: bytes, *, max_bytes: int,
                 timeout: float | None) -> None:
    log_path = base / CALL_LOG_FILENAME
    backup_path = base / CALL_LOG_BACKUP_FILENAME
    with store_lock.mutation_lock(
            _lock_path(base), timeout=timeout, purpose="MCP 访问记录"):
        if log_path.exists() and not log_path.is_file():
            raise IsADirectoryError(CALL_LOG_FILENAME)
        size = log_path.stat().st_size if log_path.is_file() else 0
        if size and size + len(line) > max_bytes:
            if backup_path.exists() and not backup_path.is_file():
                raise IsADirectoryError(CALL_LOG_BACKUP_FILENAME)
            if backup_path.exists():
                backup_path.unlink()
            os.replace(log_path, backup_path)
            size = 0
        prefix = b""
        if size:
            try:
                with log_path.open("rb") as stream:
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b"\n":
                        prefix = b"\n"
            except OSError:
                pass
        with log_path.open("ab") as stream:
            stream.write(prefix + line)
            stream.flush()


def ensure_call_log_writable(data_dir: str | os.PathLike[str] | None = None, *,
                             max_bytes: int | None = None,
                             timeout: float | None = None) -> None:
    """Prove the call log can be opened/rotated for writing before a write tool."""
    base = _resolve_data_dir(data_dir)
    log_path = base / CALL_LOG_FILENAME
    backup_path = base / CALL_LOG_BACKUP_FILENAME
    try:
        with store_lock.mutation_lock(
                _lock_path(base), timeout=timeout, purpose="MCP 访问记录"):
            if backup_path.exists() and not backup_path.is_file():
                raise IsADirectoryError(CALL_LOG_BACKUP_FILENAME)
            if log_path.exists() and not log_path.is_file():
                raise IsADirectoryError(CALL_LOG_FILENAME)
            with log_path.open("ab"):
                pass
            if backup_path.exists():
                with backup_path.open("ab"):
                    pass
            # The parent must accept new files for rotation later; prove it
            # now without leaving a probe behind.
            probe = base / f".{CALL_LOG_FILENAME}.probe-{os.getpid()}"
            try:
                with probe.open("ab"):
                    pass
            finally:
                try:
                    probe.unlink()
                except OSError:
                    pass
    except Exception as exc:  # noqa: BLE001 - fixed safe error
        raise CallLogWriteError(CALL_LOG_UNAVAILABLE_MESSAGE) from exc


def _read_file(path: Path) -> list[dict[str, Any]]:
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            parsed = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, TypeError):
            continue
        item = _normalize_record(parsed)
        if item is not None:
            rows.append(item)
    return rows


def read_calls(data_dir: str | os.PathLike[str] | None = None, *,
               task_id: Any = None, project_id: Any = None,
               tool: Any = None, limit: int | None = None,
               newest_first: bool = True) -> list[dict[str, Any]]:
    """Read recorded calls without writing anything or touching task state.

    Filters are exact safe IDs/tool names.  Malformed/torn lines are ignored.
    ``newest_first`` returns the most recent records first.
    """
    base = _resolve_data_dir(data_dir)
    rows = _read_file(base / CALL_LOG_BACKUP_FILENAME)
    rows.extend(_read_file(base / CALL_LOG_FILENAME))

    def wanted(value: Any, *, token: bool = False) -> Optional[str]:
        if value is None:
            return None
        raw = str(value).strip()
        if not raw:
            return None
        safe = (_safe_token(raw, max_len=_MAX_TOOL) if token
                else _safe_token(raw, max_len=_MAX_ID))
        return safe or "\0"

    wanted_task = wanted(task_id)
    wanted_project = wanted(project_id)
    wanted_tool = wanted(tool, token=True)
    if (wanted_task == "\0" or wanted_project == "\0"
            or wanted_tool == "\0"):
        return []
    if wanted_task is not None:
        rows = [row for row in rows if row["task_id"] == wanted_task]
    if wanted_project is not None:
        rows = [row for row in rows if row["project_id"] == wanted_project]
    if wanted_tool is not None:
        rows = [row for row in rows if row["tool"] == wanted_tool]
    if limit is not None:
        if isinstance(limit, bool):
            limit = int(limit)
        if int(limit) <= 0:
            return []
        rows = rows[-int(limit):]
    if newest_first:
        rows = list(reversed(rows))
    return [dict(row) for row in rows]


def _report_log_failure(errstream: Any = None) -> None:
    stream = sys.stderr if errstream is None else errstream
    try:
        stream.write(CALL_LOG_STDERR_MESSAGE)
        stream.flush()
    except Exception:  # noqa: BLE001 - stderr failure must not break reads
        pass


def _call_log_error() -> dict[str, Any]:
    # Same zero-body error shape as the access gate; fixed message only.
    return {
        "ok": False,
        "error": {
            "code": CALL_LOG_UNAVAILABLE_CODE,
            "message": CALL_LOG_UNAVAILABLE_MESSAGE,
        },
    }


def _result_code(result: Mapping[str, Any]) -> str:
    if result.get("ok") is True:
        return RESULT_OK
    error = result.get("error")
    if isinstance(error, Mapping):
        code = error.get("code")
        if isinstance(code, str) and code.strip():
            return _safe_code(code)
    return RESULT_ERROR


def logged_guarded_tool_call(
        data_dir: str | os.PathLike[str] | None, handler,
        *, tool: str, client: Any = None, client_name: Any = None,
        client_version: Any = None, project_id: Any = None,
        task_id: Any = None, require_suggestions: bool = False,
        require_export: bool = False, mutating: bool | None = None,
        count: int | None = None, extra_secrets: Any = (),
        timestamp: Any = "", errstream: Any = None,
        max_bytes: int | None = None,
        timeout: float | None = None) -> dict[str, Any]:
    """Run one MCP tool through access+output gates and record its call.

    Write/export-style tools are refused before the handler runs when the call
    log is unavailable.  Read tools still execute, and the logging failure is
    reported on *errstream* (fixed text, no arguments/content/paths).
    """
    try:
        base = _resolve_data_dir(data_dir)
    except CallLogWriteError:
        _report_log_failure(errstream)
        return _call_log_error()
    tool_name = _safe_token(tool, max_len=_MAX_TOOL)
    write_tool = is_mutating_tool(tool) if mutating is None else bool(mutating)
    if write_tool:
        try:
            ensure_call_log_writable(base, max_bytes=max_bytes, timeout=timeout)
        except CallLogWriteError:
            _report_log_failure(errstream)
            return _call_log_error()

    grant_box: dict[str, str] = {}

    def capture(grant):
        grant_box["project_id"] = str(getattr(grant, "project_id", "") or "")
        grant_box["task_id"] = str(getattr(grant, "task_id", "") or "")
        return handler(grant)

    try:
        result = access.guarded_tool_call(
            base, capture, project_id=project_id, task_id=task_id,
            require_suggestions=require_suggestions,
            require_export=require_export, extra_secrets=extra_secrets)
    except Exception:  # noqa: BLE001 - access wrapper should not raise
        result = {
            "ok": False,
            "error": {"code": "error", "message": "工具执行失败。"},
        }
    code = _result_code(result)
    if result.get("ok") is True:
        rows = _normalize_count(count) if count is not None else result_count(
            result.get("result"))
    else:
        rows = 0
    record_project = grant_box.get("project_id") or (
        str(project_id) if project_id is not None else "")
    record_task = grant_box.get("task_id") or (
        str(task_id) if task_id is not None else "")
    try:
        record_call(
            base, tool=tool_name or str(tool or ""), result_code=code,
            count=rows, project_id=record_project, task_id=record_task,
            client=client, client_name=client_name,
            client_version=client_version, timestamp=timestamp,
            max_bytes=max_bytes, timeout=timeout,
            extra_secrets=extra_secrets)
    except Exception:  # noqa: BLE001 - any append failure follows log policy
        _report_log_failure(errstream)
        # The handler has already run.  For a successful call return the real
        # result plus a fixed warning; never lie that a write was refused (an
        # Agent would retry and duplicate the write).  Only the pre-flight
        # check above may return the refusal error.
        if result.get("ok") is True:
            return {**result, "warning": CALL_LOG_WARNING_MESSAGE}
    return result


# Short alias used by tool modules; keeps the static access-gate check
# (which looks for a call to a guarded tool wrapper) satisfied.
tool_call = logged_guarded_tool_call

SOURCE_MCP = _operation_log.SOURCE_MCP

__all__ = [
    "CALL_LOG_BACKUP_FILENAME",
    "CALL_LOG_FILENAME",
    "CALL_LOG_LOCK_RELATIVE",
    "CALL_LOG_STDERR_MESSAGE",
    "CALL_LOG_UNAVAILABLE_CODE",
    "CALL_LOG_UNAVAILABLE_MESSAGE",
    "CALL_LOG_WARNING_MESSAGE",
    "CALL_LOG_VERSION",
    "MAX_CALL_LOG_BYTES",
    "RESULT_DENIED",
    "RESULT_ERROR",
    "RESULT_OK",
    "SOURCE_MCP",
    "CallLogWriteError",
    "call_log_backup_path",
    "call_log_path",
    "client_info_from_message",
    "ensure_call_log_writable",
    "is_mutating_tool",
    "logged_guarded_tool_call",
    "read_calls",
    "record_call",
    "result_count",
    "tool_call",
]
