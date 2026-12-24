"""Central validation for task (job) IDs used as directory names.

Task IDs are generated as 16-character lowercase hex digests
(``core.file_job_id`` / ``core.task_job_id``), but legacy tasks and imported
or synthetic tasks may use other single-component names, including Chinese
names and names containing spaces (for example ``job-导出 1``).  No persisted
format changes here: the rule only rejects values that are empty, relative
path tokens, path separators, drive/UNC/absolute paths, NUL/control
characters, Windows reserved device names, or a trailing dot (Windows strips
it, so ``a.`` would address task ``a`` and ``...`` the data directory).

The check is pure string validation: it must run before any filesystem access
so an invalid ID can never resolve a state file outside the data directory.
"""
from __future__ import annotations

from typing import Any

_TRAVERSAL_NAMES = frozenset({".", ".."})
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *{f"COM{index}" for index in range(1, 10)},
    *{f"LPT{index}" for index in range(1, 10)},
})


class InvalidJobIdError(ValueError):
    """Raised when a task ID is not a safe single path component."""


def normalize_job_id(value: Any) -> str:
    """Return the trimmed text form of a task ID (``None`` becomes empty)."""
    if value is None:
        return ""
    return str(value).strip()


def is_valid_job_id(value: Any) -> bool:
    """True when *value* is a safe, non-empty single-component task ID."""
    text = normalize_job_id(value)
    if not text or text in _TRAVERSAL_NAMES:
        return False
    if "/" in text or "\\" in text or ":" in text:
        return False
    if text.endswith("."):
        return False
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in text):
        return False
    stem = text.split(".", 1)[0].rstrip(" ").upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        return False
    return True


def validate_job_id(value: Any) -> str:
    """Return the normalized valid ID or raise :class:`InvalidJobIdError`."""
    text = normalize_job_id(value)
    if not is_valid_job_id(text):
        raise InvalidJobIdError("任务不存在或任务 ID 无效。")
    return text


def require_job_id(value: Any) -> str:
    """Application-layer validation: invalid IDs are reported as not found."""
    try:
        return validate_job_id(value)
    except InvalidJobIdError:
        from folith.application.commands import JobNotFoundError  # noqa: PLC0415

        raise JobNotFoundError("任务不存在或任务 ID 无效。") from None


__all__ = [
    "InvalidJobIdError",
    "is_valid_job_id",
    "normalize_job_id",
    "require_job_id",
    "validate_job_id",
]
