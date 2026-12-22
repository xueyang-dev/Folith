"""One output-cleaning boundary for every MCP response (#487).

MCP tools must hand their payloads (and errors/log lines) through this module
before anything crosses the stdio/Agent boundary.  Two rules live here:

* **Secrets are exact values, not guessed shapes.**  Known credential values
  are collected from the data directory's credential files, the task state and
  ``extra_secrets``, using the shared inspection collector and scrubber.  No
  regex guesses what an API key "looks like", so arbitrary fake-key shapes are
  scrubbed wherever the value was known.
* **Local paths and data-directory plumbing are removed.**  Keys named
  ``data_dir`` are dropped, ``next_command`` values carrying ``--data-dir`` are
  dropped, and absolute paths rooted in this machine's data/home/temp/cwd
  locations are replaced.  Ordinary manuscript text that merely looks like a
  path (URLs, relative paths, ``/api/v1/...``) is preserved outside error/path
  fields.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

from folith.application.inspection import _collect_secret_values, _scrub
from folith.credential_files import CREDENTIAL_FILE_NAMES

SECRET_PLACEHOLDER = "***"
PATH_PLACEHOLDER = "<local-path>"

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_DATA_DIR_FLAG = re.compile(r"(?i)(?:^|\s)--data-dir(?:=|\s|$)")
_URL_TEXT = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_CREDENTIAL_PAIR = re.compile(
    r"(?i)(?:[\"']?(?:api[_-]?key|apikey|token|secret|password|passwd|"
    r"authorization|x-api-key|access[_-]?token|client[_-]?secret)[\"']?"
    r"\s*[:=]\s*)"
    r"(?:\"([^\"]{3,})\"|'([^']{3,})'|([^\s,;)\]}&#'\"]+))")
_AUTH_VALUE = re.compile(r"(?i)\b(?:bearer|basic)\s+([^\s,;)\]}&#'\"]+)")
_POSIX_ABS_PATH = re.compile(
    r"(?<![\w:/~])(/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+)")
_WIN_ABS_PATH = re.compile(
    r"(?<![\w])([A-Za-z]:[\\/][^\s\"'<>,;)\]}，。；：）】》]+)")
_PATH_SUFFIX = r"(?:[\\/][^\s\"'<>,;)\]}，。；：）】》]*)?"
_IGNORED_SECRETS = frozenset({
    "bearer", "basic", "none", "null", "true", "false", "undefined",
    "redacted", "***", "<redacted>", "<local-path>",
})
_ERROR_KEYS = frozenset({
    "error", "errors", "last_model_error", "message", "hint", "detail",
    "details", "traceback", "stderr", "stdout", "exception",
    "failure_reason", "reason", "log", "logs",
})
_SECRET_SCAN_KEYS = _ERROR_KEYS | frozenset({
    "entries", "records", "lines", "text",
})
_PATH_KEYS = frozenset({
    "path", "file_path", "source_path", "log_path", "output_path",
    "directory", "dir", "root", "base_dir", "cache_dir", "file",
    "export_dir", "export_path", "runtime_log_path", "technical_log_path",
})


def _usable_secret(value: str) -> bool:
    text = str(value or "").strip()
    if len(text) < 3:
        return False
    if text.casefold() in _IGNORED_SECRETS:
        return False
    return not set(text) <= {"*"}


def collect_secrets_from_text(text: object) -> set[str]:
    """Collect exact credential values visible in free-form text/URLs/log lines."""
    raw = "" if text is None else str(text)
    found: set[str] = set()
    if not raw:
        return found
    for match in _URL_TEXT.finditer(raw):
        found.update(_collect_secret_values({"url": match.group(0)}))
    if "://" in raw:
        found.update(_collect_secret_values({"text": raw}))
    for match in _CREDENTIAL_PAIR.finditer(raw):
        for value in match.groups():
            if not value:
                continue
            stripped = value.strip()
            auth_match = re.match(r"(?i)(?:bearer|basic)\s+(.+)", stripped)
            if auth_match:
                stripped = auth_match.group(1).strip()
            if _usable_secret(stripped):
                found.add(stripped)
    for match in _AUTH_VALUE.finditer(raw):
        value = match.group(1)
        if _usable_secret(value):
            found.add(value)
    return found


def _load_json_mapping(path: Path) -> tuple[Mapping[str, Any] | None, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError, UnicodeError):
        return None, ""
    try:
        data = json.loads(text)
    except ValueError:
        return None, text
    return (data if isinstance(data, Mapping) else None), text


def _safe_task_id(job_id: object) -> str:
    text = str(job_id or "").strip()
    if not text or ".." in text or not _SAFE_ID.match(text):
        return ""
    return text


def _load_task_state(data_dir: Path, task_id: object) -> Mapping[str, Any] | None:
    job_id = _safe_task_id(task_id)
    if not job_id:
        return None
    try:
        from folith.storage import job_repository  # noqa: PLC0415

        state = job_repository.load_job_state_view(
            job_id, output_dir=Path(data_dir), include_layout=False)
    except Exception:  # noqa: BLE001 - secret collection is best effort
        return None
    return state if isinstance(state, Mapping) else None


def collect_secrets(data_dir: str | Path, *sources: Any, task_id: object = None,
                    extra_secrets: Any = ()) -> set[str]:
    """Return exact secret values known from configs, task state and callers."""
    base = Path(data_dir)
    found: set[str] = set()
    for name in CREDENTIAL_FILE_NAMES:
        parsed, raw_text = _load_json_mapping(base / name)
        if parsed is not None:
            found.update(_collect_secret_values(parsed))
        if raw_text:
            found.update(collect_secrets_from_text(raw_text))
    if task_id is not None:
        state = _load_task_state(base, task_id)
        if state is not None:
            found.update(_collect_secret_values(state))
            found.update(collect_secrets_from_text(
                " ".join(str(value) for key, value in state.items()
                         if isinstance(value, str) and len(value) <= 4096)))
    for source in sources:
        if source is None:
            continue
        if isinstance(source, BaseException):
            found.update(collect_secrets_from_text(str(source)))
        elif isinstance(source, str):
            found.update(collect_secrets_from_text(source))
        elif isinstance(source, Mapping):
            found.update(_collect_secret_values(source))
        elif isinstance(source, (list, tuple)):
            found.update(_collect_secret_values({"items": list(source)[:200]}))
    if isinstance(extra_secrets, Mapping):
        found.update(_collect_secret_values(extra_secrets))
    elif isinstance(extra_secrets, str):
        found.update(collect_secrets_from_text(extra_secrets))
        if _usable_secret(extra_secrets.strip()):
            found.add(extra_secrets.strip())
    elif isinstance(extra_secrets, Iterable):
        for item in extra_secrets:
            if isinstance(item, str) and _usable_secret(item.strip()):
                found.add(item.strip())
            elif isinstance(item, Mapping):
                found.update(_collect_secret_values(item))
    return {value for value in found if _usable_secret(value)}


def _root_patterns(data_dir: str | Path) -> list[re.Pattern[str]]:
    base = Path(data_dir)
    candidates: list[Path] = []
    for candidate in (base, base.expanduser()):
        candidates.append(candidate)
        try:
            candidates.append(candidate.resolve())
            candidates.append(candidate.absolute())
        except OSError:
            pass
    try:
        candidates.extend((Path.home(), Path.home().resolve()))
    except (OSError, RuntimeError):
        pass
    try:
        candidates.append(Path.cwd())
    except OSError:
        pass
    try:
        temp_root = Path(tempfile.gettempdir())
        candidates.extend((temp_root, temp_root.resolve()))
    except Exception:  # noqa: BLE001 - temp root is best effort
        pass
    roots: set[str] = set()
    for candidate in candidates:
        text = str(candidate).rstrip("/\\")
        if text and (text.startswith("/") or text.startswith("~")
                     or re.match(r"^[A-Za-z]:[\\/]", text)):
            roots.add(text)
    patterns: list[re.Pattern[str]] = []
    for root in sorted(roots, key=len, reverse=True):
        patterns.append(re.compile(
            r"(?<![A-Za-z0-9._~-])" + re.escape(root) + _PATH_SUFFIX
            + r"(?![A-Za-z0-9._-])"))
    return patterns


def _ordered(secrets: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({str(item) for item in secrets if _usable_secret(str(item))},
                        key=len, reverse=True))


def _scrub_text(text: str, secrets: tuple[str, ...]) -> str:
    if not secrets or not text:
        return text
    return _scrub(text, secrets)


def _redact_roots(text: str, patterns: list[re.Pattern[str]]) -> str:
    for pattern in patterns:
        text = pattern.sub(PATH_PLACEHOLDER, text)
    return text


def _redact_generic_paths(text: str) -> str:
    text = _POSIX_ABS_PATH.sub(PATH_PLACEHOLDER, text)
    return _WIN_ABS_PATH.sub(PATH_PLACEHOLDER, text)


def _has_data_dir_flag(value: Any) -> bool:
    return isinstance(value, str) and bool(_DATA_DIR_FLAG.search(value))


def _collect_payload_secrets(value: Any, found: set[str], *,
                             error_context: bool = False, depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(value, str):
        if error_context:
            found.update(collect_secrets_from_text(value))
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            lower = str(key).lower()
            _collect_payload_secrets(
                item, found, depth=depth + 1,
                error_context=(error_context or lower in _SECRET_SCAN_KEYS
                               or lower in _PATH_KEYS))
        return
    if isinstance(value, (list, tuple)):
        for item in value[:200]:
            _collect_payload_secrets(item, found, depth=depth + 1,
                                     error_context=error_context)


def _mapping_secrets(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, str):
        found.update(collect_secrets_from_text(value))
    elif isinstance(value, Mapping):
        found.update(_collect_secret_values(value))
    elif isinstance(value, (list, tuple)):
        found.update(_collect_secret_values({"items": list(value)[:200]}))
    _collect_payload_secrets(value, found, error_context=False)
    return found


def _sanitize_value(value: Any, *, secrets: tuple[str, ...],
                    patterns: list[re.Pattern[str]], aggressive: bool = False) -> Any:
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            lower = key.lower()
            if lower == "data_dir":
                continue
            if lower == "next_command" and _has_data_dir_flag(item):
                continue
            safe_key = _redact_roots(_scrub_text(key, secrets), patterns)
            child_aggressive = (
                aggressive or lower in _ERROR_KEYS or lower in _PATH_KEYS)
            cleaned[safe_key] = _sanitize_value(
                item, secrets=secrets, patterns=patterns,
                aggressive=child_aggressive)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, secrets=secrets, patterns=patterns,
                                aggressive=aggressive)
                for item in value]
    if isinstance(value, str):
        text = _scrub_text(value, secrets)
        text = _redact_roots(text, patterns)
        if aggressive:
            text = _redact_generic_paths(text)
        return text
    return value


def sanitize_output(data_dir: str | Path, value: Any, *,
                    state: Mapping[str, Any] | None = None,
                    task_id: object = None, extra_secrets: Any = (),
                    secrets: Iterable[str] | None = None) -> Any:
    """Return a deep copy safe to hand to an Agent.

    The function never writes to ``data_dir``.  It removes ``data_dir`` keys,
    ``next_command`` entries carrying ``--data-dir``, known secret values,
    local absolute paths, and scrubs error/path fields; ordinary content text
    is only touched where it contains a known secret or an actual local root.
    """
    base = Path(data_dir)
    found: set[str] = set()
    if secrets is not None:
        found.update(str(item) for item in secrets)
    else:
        found.update(collect_secrets(base, state, task_id=task_id,
                                     extra_secrets=extra_secrets))
        found.update(_mapping_secrets(value))
    ordered = _ordered(found)
    patterns = _root_patterns(base)
    return _sanitize_value(value, secrets=ordered, patterns=patterns)


sanitize_for_agent = sanitize_output
sanitize_tool_result = sanitize_output


def _clean_error_string(text: object, secrets: tuple[str, ...],
                        patterns: list[re.Pattern[str]]) -> str:
    raw = "" if text is None else str(text)
    cleaned = _scrub_text(raw, secrets)
    cleaned = _redact_roots(cleaned, patterns)
    return _redact_generic_paths(cleaned)


def sanitize_error_text(data_dir: str | Path, text: object, *,
                        state: Mapping[str, Any] | None = None,
                        task_id: object = None, extra_secrets: Any = (),
                        secrets: Iterable[str] | None = None) -> str:
    """Scrub an error/log line with all known secrets and local paths removed."""
    base = Path(data_dir)
    raw = "" if text is None else str(text)
    found: set[str] = set() if secrets is None else {str(item) for item in secrets}
    if secrets is None:
        found.update(collect_secrets(base, state, task_id=task_id,
                                     extra_secrets=extra_secrets))
    found.update(collect_secrets_from_text(raw))
    return _clean_error_string(raw, _ordered(found), _root_patterns(base))


def sanitize_error(data_dir: str | Path, error: Any, *,
                   state: Mapping[str, Any] | None = None,
                   task_id: object = None, extra_secrets: Any = ()) -> Any:
    """Shape and scrub one exception/error payload for an Agent-facing reply."""
    base = Path(data_dir)
    patterns = _root_patterns(base)
    if isinstance(error, Mapping):
        found = collect_secrets(base, state, task_id=task_id,
                                extra_secrets=extra_secrets)
        found.update(_mapping_secrets(error))
        return _sanitize_value(error, secrets=_ordered(found),
                               patterns=patterns, aggressive=True)
    if isinstance(error, BaseException):
        raw = str(error)
        code_raw = getattr(error, "code", "")
        hint_raw = getattr(error, "hint", "")
        found = collect_secrets(base, state, task_id=task_id,
                                extra_secrets=extra_secrets)
        for text in (raw, str(code_raw or ""), str(hint_raw or "")):
            found.update(collect_secrets_from_text(text))
        secrets = _ordered(found)
        result: dict[str, Any] = {
            "type": type(error).__name__,
            "message": _clean_error_string(raw, secrets, patterns),
        }
        if str(code_raw or "").strip():
            result["code"] = _clean_error_string(code_raw, secrets, patterns)
        if str(hint_raw or "").strip():
            result["hint"] = _clean_error_string(hint_raw, secrets, patterns)
        return result
    return {"message": sanitize_error_text(
        base, str(error), state=state, task_id=task_id,
        extra_secrets=extra_secrets)}


sanitize_tool_error = sanitize_error


def sanitize_log_lines(data_dir: str | Path, lines: Iterable[Any], *,
                       state: Mapping[str, Any] | None = None,
                       task_id: object = None,
                       extra_secrets: Any = ()) -> list[str]:
    """Scrub a list of log lines (URL credentials, labels, secrets, paths)."""
    base = Path(data_dir)
    raw_lines = ["" if line is None else str(line) for line in lines]
    found = collect_secrets(base, state, task_id=task_id,
                            extra_secrets=extra_secrets)
    combined = "\n".join(raw_lines)
    found.update(collect_secrets_from_text(combined))
    secrets = _ordered(found)
    patterns = _root_patterns(base)
    return [_clean_error_string(line, secrets, patterns) for line in raw_lines]


__all__ = [
    "PATH_PLACEHOLDER",
    "SECRET_PLACEHOLDER",
    "collect_secrets",
    "collect_secrets_from_text",
    "sanitize_error",
    "sanitize_error_text",
    "sanitize_for_agent",
    "sanitize_log_lines",
    "sanitize_output",
    "sanitize_tool_error",
    "sanitize_tool_result",
]
