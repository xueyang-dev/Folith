"""One output-cleaning boundary for every MCP response (#487, OC-377).

MCP tools must hand their payloads (and errors/log lines) through this module
before anything crosses the stdio/Agent boundary.  Three rules live here:

* **Ordinary content is scrubbed only with known secrets.**  Known secrets are
  exact values from credential files, task-state credential fields, connection
  URL credentials/parameters and explicit ``extra_secrets`` (respecting the
  shared credential markers and query keys).  Free text in the result payload
  is never a secret source; a key that merely happens to be called ``secret``
  or ``token`` is data, not a credential.
* **Guesses from free text stay inside that error/log string.**  Values inferred
  from labels/URLs in one error or log string only scrub that same string, never
  the rest of the response.
* **Local paths and data-directory plumbing are removed.**  Keys named
  ``data_dir`` are dropped, ``next_command`` values carrying ``--data-dir`` are
  dropped, absolute values of ``*path``/``*dir``/``*file``/``*folder``/
  ``*directory`` keys become one placeholder, and machine roots (home, data
  dir, temp, cwd; both slash styles and case-insensitive) are redacted.
  Ordinary manuscript text is preserved for known short/placeholder secrets
  and ordinary path-like words.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

from folith.application.inspection import _url_credential_values
from folith.credential_files import CREDENTIAL_FILE_NAMES
from folith.model_roles import CREDENTIAL_QUERY_KEYS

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
_AUTH_HEADER = re.compile(r"(?i)^(?:bearer|basic)\s+(.+)$")
_POSIX_ABS_PATH = re.compile(
    r"(?<![\w:/~])(/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+)")
_WIN_ABS_PATH = re.compile(
    r"(?<![\w])([A-Za-z]:[\\/][^\s\"'<>,;)\]}，。；：）】》]+)")
_WIN_DRIVE_ROOT = re.compile(r"^[A-Za-z]:[\\/]")
_PATH_SUFFIX = r"(?:[\\/][^\s\"'<>,;)\]}，。；：）】》]*)*"
_PATH_KEY_SUFFIXES = ("path", "dir", "file", "folder", "directory")
_IGNORED_SECRETS = frozenset({
    "bearer", "basic", "none", "null", "true", "false", "undefined",
    "redacted", "***", "<redacted>", "<local-path>",
})
#: Short or placeholder-like known values stay out of ordinary content only;
#: errors and logs still scrub them.
_BODY_MIN_SECRET_CHARS = 8
_BODY_PLACEHOLDER_SECRETS = _IGNORED_SECRETS | frozenset({
    "test", "testing", "demo", "example", "sample", "placeholder",
    "changeme", "change-me", "change_me", "ollama", "empty", "local",
    "local-gateway", "secret", "password", "passwd", "token", "api_key",
    "apikey", "api-key", "key", "default", "unset", "not-set", "n/a",
    "na", "your-api-key", "your_api_key", "your-key", "your_key",
    "xxx", "xxxx",
})
_ERROR_KEYS = frozenset({
    "error", "errors", "last_model_error", "message", "hint", "detail",
    "details", "traceback", "stderr", "stdout", "exception",
    "failure_reason", "reason", "log", "logs",
})
#: Fields whose strings may be scrubbed with guesses from that same string.
#: ``text`` is ordinary content unless nested under an error/log field.
_PATH_KEYS = frozenset({
    "path", "file_path", "source_path", "log_path", "output_path",
    "directory", "dir", "root", "base_dir", "cache_dir", "file",
    "export_dir", "export_path", "runtime_log_path", "technical_log_path",
})
_CREDENTIAL_CONTAINERS = frozenset({
    "parameters", "connection_params", "headers", "header",
})
_CREDENTIAL_FIELD_NAMES = frozenset({
    "api_key", "apikey", "api-key", "x-api-key", "x_api_key",
    "reviewer_api_key", "auxiliary_api_key", "password", "passwd",
    "authorization", "proxy_authorization", "secret", "token",
    "access_token", "refresh_token", "auth_token", "client_secret",
})
_NORMALIZED_QUERY_KEYS = frozenset(
    str(key).lower().replace("-", "_") for key in CREDENTIAL_QUERY_KEYS)
_NON_CREDENTIAL_BRANCHES = frozenset(_ERROR_KEYS) | frozenset({
    "text", "entries", "records", "lines", "pairs", "paras",
    "human_actions", "annotations", "findings", "warnings", "log",
    "operation_log", "runtime_events", "events", "delivery_snapshots",
    "translation_candidates", "source_paras", "source_units", "segments",
    "reviews", "cases", "notes", "note", "document_profile", "style_guide",
    "theory", "p3_md", "p3_sections", "compliance_record",
    "academic_state", "translation_truth", "retrospective_evidence",
    "runtime", "progress", "entity_registry", "glossary",
})


def _usable_secret(value: str) -> bool:
    text = str(value or "").strip()
    if len(text) < 3:
        return False
    if text.casefold() in _IGNORED_SECRETS:
        return False
    return not set(text) <= {"*"}


def _body_secret_eligible(value: str) -> bool:
    text = str(value or "").strip()
    if len(text) < _BODY_MIN_SECRET_CHARS:
        return False
    if text.casefold() in _BODY_PLACEHOLDER_SECRETS:
        return False
    return _usable_secret(text)


def _is_url_key(key: str) -> bool:
    lower = key.lower()
    return (lower == "url" or lower.endswith("_url")
            or lower in {"endpoint", "endpoint_url", "uri", "base_uri"})


def _is_credential_key(key: str, *, container: bool = False,
                       allow_bare_secrets: bool = True) -> bool:
    lower = key.lower()
    normalized = lower.replace("-", "_")
    if normalized in {"secret", "token"} and not allow_bare_secrets \
            and not container:
        return False
    if lower in _CREDENTIAL_FIELD_NAMES or normalized in _CREDENTIAL_FIELD_NAMES:
        return True
    if container:
        if normalized in _NORMALIZED_QUERY_KEYS:
            return True
        if any(marker in normalized for marker in
               ("api_key", "apikey", "token", "secret", "password", "passwd")):
            return True
    return False


def _auth_value(value: str) -> str:
    text = str(value or "").strip()
    match = _AUTH_HEADER.match(text)
    return match.group(1).strip() if match else text


def collect_secrets_from_text(text: object) -> set[str]:
    """Collect exact credential values visible in free-form text/URLs/log lines."""
    raw = "" if text is None else str(text)
    found: set[str] = set()
    if not raw:
        return found
    for match in _URL_TEXT.finditer(raw):
        found.update(_url_credential_values(match.group(0)))
    if "://" in raw:
        for value in re.findall(r"https?://[^\s\"'<>]+", raw, re.IGNORECASE):
            found.update(_url_credential_values(value))
    for match in _CREDENTIAL_PAIR.finditer(raw):
        for value in match.groups():
            if not value:
                continue
            stripped = _auth_value(value)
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


def _walk_credentials(value: Any, found: set[str], *, depth: int = 0,
                      container: bool = False,
                      allow_bare_secrets: bool = True,
                      skip_branches: frozenset[str] = frozenset()) -> None:
    if depth > 8:
        return
    if isinstance(value, Mapping):
        for raw_key, item in value.items():
            key = str(raw_key)
            lower = key.lower()
            if lower in skip_branches:
                continue
            if isinstance(item, Mapping):
                _walk_credentials(
                    item, found, depth=depth + 1,
                    container=(container or lower in _CREDENTIAL_CONTAINERS),
                    allow_bare_secrets=allow_bare_secrets,
                    skip_branches=skip_branches)
            elif isinstance(item, (list, tuple)):
                for sub in list(item)[:200]:
                    _walk_credentials(
                        sub, found, depth=depth + 1, container=container,
                        allow_bare_secrets=allow_bare_secrets,
                        skip_branches=skip_branches)
            elif isinstance(item, str):
                if lower in {"authorization", "proxy_authorization"}:
                    text = _auth_value(item)
                    if text:
                        found.add(text)
                elif _is_url_key(lower):
                    found.update(_url_credential_values(item))
                elif _is_credential_key(
                        lower, container=container,
                        allow_bare_secrets=allow_bare_secrets):
                    text = item.strip()
                    if text:
                        found.add(text)
    elif isinstance(value, (list, tuple)):
        for item in list(value)[:200]:
            _walk_credentials(item, found, depth=depth + 1,
                              container=container,
                              allow_bare_secrets=allow_bare_secrets,
                              skip_branches=skip_branches)


def _state_secret_values(state: Mapping[str, Any], *,
                         allow_bare_secrets: bool = True) -> set[str]:
    found: set[str] = set()
    _walk_credentials(state, found, allow_bare_secrets=allow_bare_secrets,
                      skip_branches=_NON_CREDENTIAL_BRANCHES)
    return found


def collect_secrets(data_dir: str | Path, *sources: Any, task_id: object = None,
                    extra_secrets: Any = (), state: Mapping[str, Any] | None = None,
                    ) -> set[str]:
    """Return exact known secret values from configs/state/callers.

    Returned payload data is never inspected here.  Optional ``sources`` keep
    explicit error/log strings usable on their own; mapping sources are treated
    as state-like structures and skip free-text branches.
    """
    base = Path(data_dir)
    found: set[str] = set()
    for name in CREDENTIAL_FILE_NAMES:
        parsed, _raw_text = _load_json_mapping(base / name)
        if parsed is not None:
            _walk_credentials(parsed, found)
    if state is not None:
        found.update(_state_secret_values(state))
    if task_id is not None:
        loaded = _load_task_state(base, task_id)
        if loaded is not None:
            found.update(_state_secret_values(loaded))
    for source in sources:
        if source is None:
            continue
        if isinstance(source, BaseException):
            found.update(collect_secrets_from_text(str(source)))
        elif isinstance(source, str):
            found.update(collect_secrets_from_text(source))
        elif isinstance(source, Mapping):
            found.update(_state_secret_values(
                source, allow_bare_secrets=False))
        elif isinstance(source, (list, tuple)):
            for item in list(source)[:200]:
                if isinstance(item, Mapping):
                    found.update(_state_secret_values(
                        item, allow_bare_secrets=False))
                elif isinstance(item, str):
                    found.update(collect_secrets_from_text(item))
    if isinstance(extra_secrets, Mapping):
        found.update(_state_secret_values(extra_secrets))
    elif isinstance(extra_secrets, str):
        found.update(collect_secrets_from_text(extra_secrets))
        stripped = extra_secrets.strip()
        if _usable_secret(stripped):
            found.add(stripped)
    elif isinstance(extra_secrets, Iterable):
        for item in extra_secrets:
            if isinstance(item, str) and _usable_secret(item.strip()):
                found.add(item.strip())
            elif isinstance(item, Mapping):
                found.update(_state_secret_values(item))
    return {value for value in found if _usable_secret(value)}


def _root_regex(root: str) -> re.Pattern[str] | None:
    text = str(root or "").rstrip("/\\")
    if not text:
        return None
    body = "".join("[\\\\/]" if char in "/\\" else re.escape(char)
                   for char in text)
    if _WIN_DRIVE_ROOT.match(text):
        prefix = ""
    elif text.startswith("/") or text.startswith("\\"):
        prefix = r"(?:[A-Za-z]:)?"
    else:
        return None
    pattern = (r"(?<![A-Za-z0-9._~-])" + prefix + body + _PATH_SUFFIX
               + r"(?![A-Za-z0-9._-])")
    return re.compile(pattern, re.IGNORECASE)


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
        if text and (text.startswith("/") or text.startswith("\\")
                     or text.startswith("~")
                     or _WIN_DRIVE_ROOT.match(text)):
            roots.add(text)
    patterns: list[re.Pattern[str]] = []
    for root in sorted(roots, key=len, reverse=True):
        pattern = _root_regex(root)
        if pattern is not None:
            patterns.append(pattern)
    return patterns


def _ordered(secrets: Iterable[str], *, body: bool = False) -> tuple[str, ...]:
    def eligible(value: str) -> bool:
        return (_body_secret_eligible(value) if body
                else _usable_secret(value))
    return tuple(sorted({str(item) for item in secrets if eligible(str(item))},
                        key=len, reverse=True))


def _scrub_text(text: str, secrets: tuple[str, ...]) -> str:
    if not secrets or not text:
        return text
    for secret in secrets:
        if secret and secret in text:
            text = text.replace(secret, SECRET_PLACEHOLDER)
    return text


def _redact_roots(text: str, patterns: list[re.Pattern[str]]) -> str:
    for pattern in patterns:
        text = pattern.sub(PATH_PLACEHOLDER, text)
    return text


def _redact_generic_paths(text: str) -> str:
    text = _POSIX_ABS_PATH.sub(PATH_PLACEHOLDER, text)
    return _WIN_ABS_PATH.sub(PATH_PLACEHOLDER, text)


def _has_data_dir_flag(value: Any) -> bool:
    return isinstance(value, str) and bool(_DATA_DIR_FLAG.search(value))


def _is_path_key(key: str) -> bool:
    return key.lower().endswith(_PATH_KEY_SUFFIXES)


def _is_absolute_path_value(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return False
    return (text.startswith("/") or text.startswith("\\")
            or bool(_WIN_DRIVE_ROOT.match(text)))


def _local_guesses(text: str) -> set[str]:
    return {value for value in collect_secrets_from_text(text)
            if _usable_secret(value)}


def _sanitize_string(value: str, *, body_secrets: tuple[str, ...],
                     error_secrets: tuple[str, ...],
                     patterns: list[re.Pattern[str]], aggressive: bool,
                     local_error: bool) -> str:
    if local_error:
        local = _local_guesses(value)
        secrets = _ordered((*error_secrets, *local)) if local else error_secrets
    else:
        secrets = body_secrets
    text = _scrub_text(value, secrets)
    text = _redact_roots(text, patterns)
    if aggressive:
        text = _redact_generic_paths(text)
    return text


def _sanitize_value(value: Any, *, body_secrets: tuple[str, ...],
                    error_secrets: tuple[str, ...],
                    patterns: list[re.Pattern[str]], aggressive: bool = False,
                    local_error: bool = False,
                    log_context: bool = False) -> Any:
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            lower = key.lower()
            if lower == "data_dir":
                continue
            if lower == "next_command" and _has_data_dir_flag(item):
                continue
            safe_key = _scrub_text(key, body_secrets)
            safe_key = _redact_roots(safe_key, patterns)
            if _is_path_key(key) and _is_absolute_path_value(item):
                cleaned[safe_key] = PATH_PLACEHOLDER
                continue
            child_aggressive = (
                aggressive or lower in _ERROR_KEYS or lower in _PATH_KEYS)
            child_local = (local_error or lower in _ERROR_KEYS
                           or (lower == "text" and log_context))
            child_log = lower in {"entries", "records", "lines"}
            cleaned[safe_key] = _sanitize_value(
                item, body_secrets=body_secrets, error_secrets=error_secrets,
                patterns=patterns, aggressive=child_aggressive,
                local_error=child_local, log_context=child_log)
        return cleaned
    if isinstance(value, (list, tuple)):
        if log_context:
            return [
                _sanitize_value(
                    item, body_secrets=body_secrets,
                    error_secrets=error_secrets, patterns=patterns,
                    aggressive=aggressive, local_error=local_error,
                    log_context=True)
                if not isinstance(item, str) else
                _sanitize_string(
                    item, body_secrets=body_secrets,
                    error_secrets=error_secrets, patterns=patterns,
                    aggressive=aggressive, local_error=True)
                for item in value
            ]
        return [_sanitize_value(item, body_secrets=body_secrets,
                                error_secrets=error_secrets,
                                patterns=patterns, aggressive=aggressive,
                                local_error=local_error, log_context=False)
                for item in value]
    if isinstance(value, str):
        return _sanitize_string(
            value, body_secrets=body_secrets, error_secrets=error_secrets,
            patterns=patterns, aggressive=aggressive,
            local_error=local_error)
    return value


def _known_secret_sets(data_dir: str | Path, *, state: Mapping[str, Any] | None,
                       task_id: object, extra_secrets: Any,
                       secrets: Iterable[str] | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    base = Path(data_dir)
    found: set[str] = set()
    if secrets is not None:
        found.update(str(item) for item in secrets)
    else:
        found.update(collect_secrets(base, state=state, task_id=task_id,
                                     extra_secrets=extra_secrets))
    return _ordered(found, body=True), _ordered(found)


def sanitize_output(data_dir: str | Path, value: Any, *,
                    state: Mapping[str, Any] | None = None,
                    task_id: object = None, extra_secrets: Any = (),
                    secrets: Iterable[str] | None = None) -> Any:
    """Return a deep copy safe to hand to an Agent.

    Ordinary content is scrubbed only with known secrets; error/log strings may
    additionally scrub guesses from that same string.  Free text in ``value``
    is never collected as a secret source.
    """
    base = Path(data_dir)
    body_secrets, error_secrets = _known_secret_sets(
        base, state=state, task_id=task_id, extra_secrets=extra_secrets,
        secrets=secrets)
    return _sanitize_value(
        value, body_secrets=body_secrets, error_secrets=error_secrets,
        patterns=_root_patterns(base))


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
    """Scrub one error/log string; guesses from it stay in this string only."""
    base = Path(data_dir)
    raw = "" if text is None else str(text)
    _, known = _known_secret_sets(
        base, state=state, task_id=task_id, extra_secrets=extra_secrets,
        secrets=secrets)
    found = {str(item) for item in known}
    found.update(_local_guesses(raw))
    return _clean_error_string(raw, _ordered(found), _root_patterns(base))


def sanitize_error(data_dir: str | Path, error: Any, *,
                   state: Mapping[str, Any] | None = None,
                   task_id: object = None, extra_secrets: Any = ()) -> Any:
    """Shape and scrub one exception/error payload for an Agent-facing reply."""
    base = Path(data_dir)
    patterns = _root_patterns(base)
    body_secrets, error_secrets = _known_secret_sets(
        base, state=state, task_id=task_id, extra_secrets=extra_secrets,
        secrets=None)
    if isinstance(error, Mapping):
        return _sanitize_value(
            error, body_secrets=body_secrets, error_secrets=error_secrets,
            patterns=patterns, aggressive=True, local_error=True)
    if isinstance(error, BaseException):
        raw = str(error)
        code_raw = getattr(error, "code", "")
        hint_raw = getattr(error, "hint", "")
        result: dict[str, Any] = {
            "type": type(error).__name__,
            "message": _clean_error_string(
                raw, _ordered((*error_secrets, *_local_guesses(raw))), patterns),
        }
        if str(code_raw or "").strip():
            result["code"] = _clean_error_string(
                code_raw, _ordered((*error_secrets, *_local_guesses(str(code_raw)))),
                patterns)
        if str(hint_raw or "").strip():
            result["hint"] = _clean_error_string(
                hint_raw, _ordered((*error_secrets, *_local_guesses(str(hint_raw)))),
                patterns)
        return result
    return {"message": sanitize_error_text(
        base, str(error), state=state, task_id=task_id,
        extra_secrets=extra_secrets)}


def sanitize_log_lines(data_dir: str | Path, lines: Iterable[Any], *,
                       state: Mapping[str, Any] | None = None,
                       task_id: object = None,
                       extra_secrets: Any = ()) -> list[str]:
    """Scrub each log line independently with known secrets + its own guesses."""
    base = Path(data_dir)
    _, error_secrets = _known_secret_sets(
        base, state=state, task_id=task_id, extra_secrets=extra_secrets,
        secrets=None)
    patterns = _root_patterns(base)
    cleaned: list[str] = []
    for line in lines:
        raw = "" if line is None else str(line)
        secrets = _ordered((*error_secrets, *_local_guesses(raw)))
        cleaned.append(_clean_error_string(raw, secrets, patterns))
    return cleaned


__all__ = [
    "PATH_PLACEHOLDER",
    "SECRET_PLACEHOLDER",
    "collect_secrets",
    "collect_secrets_from_text",
    "sanitize_error",
    "sanitize_error_text",
    "sanitize_log_lines",
    "sanitize_output",
]
