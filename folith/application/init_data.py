"""Explicit, idempotent data-directory initialization for the CLI.

Only ``folith init`` calls this.  Read-only commands and diagnostics keep
using :func:`folith.application.inspection.resolve_data_dir` and therefore
never create a directory.  Existing files inside the directory (saved
connections, tasks) are never touched.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from folith.application.inspection import DataDirUnusableError, resolve_data_dir

__all__ = ["initialize_data_dir"]


def initialize_data_dir(path: Optional[str] = None) -> Dict[str, Any]:
    """Create and verify the default or explicit data directory.

    Returns ``{"data_dir": str, "created": bool}``.  An existing usable
    directory is returned unchanged with ``created`` false.  A path that is a
    file, has a file as a parent, cannot be created or fails the same
    readability/writability checks as other commands raises
    :class:`DataDirUnusableError`; there is no fallback to another directory.
    """
    try:
        resolved = resolve_data_dir(path)
        return {"data_dir": str(resolved), "created": False}
    except DataDirUnusableError as exc:
        if exc.reason != "目录不存在":
            raise
        target = exc.data_dir
    try:
        target.mkdir(parents=True, exist_ok=True)
    except FileExistsError as exc:
        raise DataDirUnusableError(target, "路径被同名文件占用") from exc
    except NotADirectoryError as exc:
        raise DataDirUnusableError(target, "上级路径不是目录") from exc
    except PermissionError as exc:
        raise DataDirUnusableError(target, "没有创建权限") from exc
    except OSError as exc:
        raise DataDirUnusableError(
            target, f"无法创建（{type(exc).__name__}）") from exc
    verified = resolve_data_dir(str(target))
    return {"data_dir": str(verified), "created": True}
