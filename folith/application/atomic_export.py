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
3. Commits with ``os.rename`` on Windows or atomic ``os.link`` on POSIX (falling
   back on any non-``FileExistsError`` ``OSError`` to a final existence check +
   ``os.replace``) when ``overwrite=False``; commits with ``os.replace`` (after
   resolving symlinks so links stay intact) when ``overwrite=True``.  Calls
   ``os.fsync`` before closing (ignoring ``EINVAL``/``ENOTSUP``) and preserves
   existing POSIX permissions on a best-effort basis.
"""
from __future__ import annotations

import errno
import os
import secrets
import stat
from pathlib import Path
from typing import Sequence

_WINDOWS = os.name == "nt"
_TEMP_PREFIX = ".folith-exp-"
_TEMP_SUFFIX = ".part"
_MAX_TEMP_ATTEMPTS = 32
_FSYNC_UNSUPPORTED_ERRNOS = frozenset(
    code
    for code in (
        getattr(errno, "EINVAL", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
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
    if _WINDOWS:
        return None
    try:
        st = target.stat()
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(st.st_mode):
        return None
    return stat.S_IMODE(st.st_mode) & 0o777


def _target_exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def write_bytes_atomically(
    target: Path | str,
    data: bytes,
    *,
    overwrite: bool = True,
) -> Path:
    """Write *data* to *target* via a short-named sibling temp file and atomic commit."""
    dest = Path(target)
    if not overwrite and _target_exists(dest):
        raise FileExistsError(errno.EEXIST, f"目标文件已存在：{dest.name}", str(dest))

    # Overwriting a symlink keeps the symlink intact and atomically replaces the
    # real target file in its own directory (matching direct file-write behavior).
    if overwrite and dest.is_symlink():
        try:
            write_dest = dest.resolve()
        except RuntimeError as exc:
            raise OSError(errno.ELOOP, f"无法解析符号链接目标：{dest.name}", str(dest)) from exc
    else:
        write_dest = dest

    parent = write_dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    if not overwrite and _target_exists(write_dest):
        raise FileExistsError(errno.EEXIST, f"目标文件已存在：{dest.name}", str(dest))

    old_mode = _existing_posix_mode(write_dest) if overwrite else None
    fd, temp_path = _open_sibling_temp(parent)
    replaced = False
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError as exc:
                if exc.errno not in _FSYNC_UNSUPPORTED_ERRNOS:
                    raise
            if old_mode is not None:
                try:
                    os.fchmod(handle.fileno(), old_mode)
                except OSError:
                    pass

        if overwrite:
            os.replace(temp_path, write_dest)
            replaced = True
        elif _WINDOWS:
            # Windows os.rename refuses an existing destination atomically with
            # FileExistsError, requiring neither hard links nor a post-check gap.
            os.rename(temp_path, write_dest)
            replaced = True
        else:
            if _target_exists(write_dest):
                raise FileExistsError(errno.EEXIST, f"目标文件已存在：{dest.name}", str(dest))
            try:
                os.link(temp_path, write_dest)
            except FileExistsError:
                raise
            except OSError as exc:
                if _target_exists(write_dest):
                    raise FileExistsError(errno.EEXIST, f"目标文件已存在：{dest.name}", str(dest)) from exc
                os.replace(temp_path, write_dest)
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
