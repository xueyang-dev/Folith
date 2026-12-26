"""Shared atomic export file writer for CLI and desktop application layers.

Guarantees that an exported file on disk is either the intact previous file or
the complete new file — never truncated or half-written on ENOSPC, permission
denial, or abrupt process termination:

1. Writes bytes into a sibling temporary file with a fixed short name
   (``.folith-exp-<12 hex>.part``) so long UTF-8/Chinese filenames near the
   255-byte filesystem limit never fail with ``ENAMETOOLONG``, and any leftover
   file after ``SIGKILL`` never carries a formal export extension.
2. Uses ``os.open(..., O_WRONLY | O_CREAT | O_EXCL, 0o666)`` so newly created
   files inherit the active process umask directly from the kernel without ever
   calling ``os.umask()`` (safe in multithreaded processes).  When overwriting
   an existing POSIX file, preserves its existing permission bits.
3. Commits with atomic ``os.link`` when ``overwrite=False`` (falling back to a
   final existence check + ``os.replace`` only on filesystems where hard links
   are unsupported) so a file created between pre-check and commit is never
   clobbered; commits with ``os.replace`` when ``overwrite=True``.
"""
from __future__ import annotations

import errno
import os
import secrets
import stat
from pathlib import Path
from typing import Sequence

_TEMP_PREFIX = ".folith-exp-"
_TEMP_SUFFIX = ".part"
_MAX_TEMP_ATTEMPTS = 32
_LINK_UNSUPPORTED_ERRNOS = frozenset(
    code
    for code in (
        getattr(errno, "EPERM", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EXDEV", None),
        getattr(errno, "ENOSYS", None),
        getattr(errno, "EMLINK", None),
    )
    if code is not None
)


def _open_sibling_temp(parent: Path) -> tuple[int, Path]:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for _ in range(_MAX_TEMP_ATTEMPTS):
        candidate = parent / f"{_TEMP_PREFIX}{secrets.token_hex(6)}{_TEMP_SUFFIX}"
        try:
            fd = os.open(candidate, flags, 0o666)
        except FileExistsError:
            continue
        return fd, candidate
    raise OSError(errno.EEXIST, "无法在目标目录创建临时导出文件", str(parent))


def _existing_posix_mode(target: Path) -> int | None:
    if os.name == "nt":
        return None
    try:
        st = target.stat()
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(st.st_mode):
        return None
    return stat.S_IMODE(st.st_mode) & 0o777


def write_bytes_atomically(
    target: Path | str,
    data: bytes,
    *,
    overwrite: bool = True,
) -> Path:
    """Write *data* to *target* via a short-named sibling temp file and atomic commit."""
    dest = Path(target)
    if not overwrite and dest.exists():
        raise FileExistsError(errno.EEXIST, f"目标文件已存在：{dest.name}", str(dest))

    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    if not overwrite and dest.exists():
        raise FileExistsError(errno.EEXIST, f"目标文件已存在：{dest.name}", str(dest))

    old_mode = _existing_posix_mode(dest) if overwrite else None
    fd, temp_path = _open_sibling_temp(parent)
    replaced = False
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            if old_mode is not None:
                os.fchmod(handle.fileno(), old_mode)

        if overwrite:
            os.replace(temp_path, dest)
            replaced = True
        else:
            if dest.exists():
                raise FileExistsError(errno.EEXIST, f"目标文件已存在：{dest.name}", str(dest))
            try:
                os.link(temp_path, dest)
            except FileExistsError:
                raise
            except OSError as exc:
                if exc.errno not in _LINK_UNSUPPORTED_ERRNOS:
                    raise
                if dest.exists():
                    raise FileExistsError(errno.EEXIST, f"目标文件已存在：{dest.name}", str(dest)) from exc
                os.replace(temp_path, dest)
                replaced = True
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if not replaced:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
    return dest


def format_write_error(
    target_name: str,
    exc: OSError,
    *,
    written_names: Sequence[str] = (),
) -> str:
    """Format a clear user-facing write error, naming the failed file and any prior outputs."""
    if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32, 33):
        base = f"无法写入 {target_name}（目标文件可能正被其他程序占用或没有写入权限）：{exc}"
    elif getattr(exc, "errno", None) == errno.ENOSPC:
        base = f"无法写入 {target_name}（磁盘空间不足）：{exc}"
    else:
        base = f"无法写入 {target_name}：{exc}"
    if written_names:
        return f"{base}（此前已完整写入 {len(written_names)} 个文件：{'、'.join(written_names)}）"
    return base


__all__ = ["format_write_error", "write_bytes_atomically"]
