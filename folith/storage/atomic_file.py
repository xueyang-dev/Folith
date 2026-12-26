"""Atomic replacement while Windows readers briefly hold the old file open."""
import os
from contextlib import contextmanager
from pathlib import Path
import time

_WINDOWS = os.name == "nt"

# A reader can block ``os.replace`` even when it granted FILE_SHARE_DELETE:
# MoveFileEx still refuses an open destination.  Readers opened through
# ``shared_text_reader`` therefore pair with a POSIX rename, which is allowed
# to replace an open file.  Antivirus and the search indexer can still hold a file
# without delete sharing for seconds, so keep the completed temp file and retry
# only the replacement - never the surrounding operation (which can include
# paid requests or state edits).
_RETRY_DELAYS = (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.5)
_RETRY_BUDGET_SECONDS = 5.0
_MAX_ATTEMPTS = 15
_RETRYABLE_WINERRORS = {5, 32, 33}

# GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
# OPEN_EXISTING.
_GENERIC_READ = 0x80000000
_SHARE_ALL = 0x1 | 0x2 | 0x4
_OPEN_EXISTING = 3


def _win_os_error(code: int) -> OSError:
    import ctypes

    error = OSError(0, ctypes.FormatError(code))
    error.winerror = code
    return error


# CreateFileW / SetFileInformationByHandle constants for a POSIX rename.
_DELETE_ACCESS = 0x00010000
_OPEN_REPARSE_POINT = 0x00200000
_FILE_RENAME_INFO_EX = 22
# REPLACE_IF_EXISTS | POSIX_SEMANTICS (Windows 10 1607 and later)
_POSIX_RENAME_FLAGS = 0x1 | 0x2
# INVALID_FUNCTION, NOT_SUPPORTED, INVALID_PARAMETER, CALL_NOT_IMPLEMENTED:
# the volume (FAT, some network shares) or Windows version has no POSIX rename.
_RENAME_UNSUPPORTED = {1, 50, 87, 120}


def _posix_rename_windows(source: Path, destination: Path) -> None:
    """Replace *destination* in one system call, even while readers hold it open.

    ``ReplaceFileW`` moves the old file away before it moves the new one in; a
    process ended in between leaves no file at all.  Windows finishes this
    rename even when the process is ended during it: 42 of 42 kills inside the
    gap kept the file.  The name can still be missing for up to about 0.4 s,
    once in tens of thousands of replacements, so readers retry.
    """
    import ctypes
    import struct

    import _winapi

    name = os.path.abspath(destination).encode("utf-16-le")
    # FILE_RENAME_INFO: DWORD flags, HANDLE root (aligned), DWORD length, name.
    header = struct.pack("@IPI", _POSIX_RENAME_FLAGS, 0, len(name))
    info = ctypes.create_string_buffer(header + name + b"\0\0")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.SetFileInformationByHandle.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel32.SetFileInformationByHandle.restype = ctypes.c_int
    handle = _winapi.CreateFile(
        str(source), _DELETE_ACCESS, _SHARE_ALL, 0, _OPEN_EXISTING,
        _OPEN_REPARSE_POINT, 0)
    try:
        if not kernel32.SetFileInformationByHandle(
                handle, _FILE_RENAME_INFO_EX, info, len(info)):
            raise _win_os_error(ctypes.get_last_error())
    finally:
        _winapi.CloseHandle(handle)


def _replace_file_windows(source: Path, destination: Path) -> None:
    try:
        _posix_rename_windows(source, destination)
    except OSError as error:
        if getattr(error, "winerror", None) not in _RENAME_UNSUPPORTED:
            raise
        source.replace(destination)


def _replace_once(source: Path, destination: Path) -> None:
    if _WINDOWS and Path(destination).exists():
        _replace_file_windows(source, destination)
    else:
        source.replace(destination)


def replace_file(source: Path, destination: Path) -> None:
    if not _WINDOWS:
        _replace_once(source, destination)
        return
    deadline = time.monotonic() + _RETRY_BUDGET_SECONDS
    failures = 0
    while True:
        try:
            _replace_once(source, destination)
            _remember_file(destination)
            return
        except OSError as error:
            if getattr(error, "winerror", None) not in _RETRYABLE_WINERRORS:
                raise
            failures += 1
            remaining = deadline - time.monotonic()
            if failures >= _MAX_ATTEMPTS or remaining <= 0:
                raise
            delay = _RETRY_DELAYS[min(failures - 1, len(_RETRY_DELAYS) - 1)]
            time.sleep(min(delay, remaining))


def unlink_file(path: Path) -> None:
    """Delete a file with the same Windows retry contract as ``replace_file``.

    Missing files count as success.  On POSIX the single delete is tried
    directly; on Windows a briefly-held handle (5/32/33) is retried with the
    replacement delays and exhaustion re-raises the last error.
    """
    target = Path(path)
    if not _WINDOWS:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        else:
            _forget_file(target)
        return
    deadline = time.monotonic() + _RETRY_BUDGET_SECONDS
    failures = 0
    while True:
        try:
            target.unlink()
            _forget_file(target)
            return
        except FileNotFoundError:
            _forget_file(target)
            return
        except OSError as error:
            code = getattr(error, "winerror", None)
            if code in (2, 3):
                _forget_file(target)
                return
            if code not in _RETRYABLE_WINERRORS:
                raise
            failures += 1
            remaining = deadline - time.monotonic()
            if failures >= _MAX_ATTEMPTS or remaining <= 0:
                raise
            delay = _RETRY_DELAYS[min(failures - 1, len(_RETRY_DELAYS) - 1)]
            time.sleep(min(delay, remaining))


@contextmanager
def _shared_reader(path, mode: str, encoding=None):
    """Open a file for reading so a concurrent replacement can proceed.

    Python's regular ``open`` omits ``FILE_SHARE_DELETE`` on Windows, so the
    rename first fails and then waits for the poller.  The GUI reads the runtime
    status once a second; this reader keeps that window from ever blocking the
    writer.  On POSIX this is a plain ``open``.
    """
    if not _WINDOWS:
        with open(path, mode, encoding=encoding) as stream:
            yield stream
        return

    import _winapi
    import msvcrt

    handle = _winapi.CreateFile(
        str(path), _GENERIC_READ, _SHARE_ALL, 0, _OPEN_EXISTING, 0, 0)
    try:
        flags = os.O_RDONLY | (os.O_BINARY if mode == "rb" else 0)
        descriptor = msvcrt.open_osfhandle(handle, flags)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise
    with os.fdopen(descriptor, mode, encoding=encoding) as stream:
        yield stream


def shared_text_reader(path, encoding: str = "utf-8"):
    return _shared_reader(path, "r", encoding)


def shared_binary_reader(path):
    """Binary counterpart to :func:`shared_text_reader` for append-only logs."""
    return _shared_reader(path, "rb")


# A reader that opens the destination during a replacement can be refused or,
# rarely, see "file not found" for a moment.  Treating that as "no state" made a
# running task read as idle for one poll.  Readers retry both.
_READ_RETRY_DELAYS = (0.005, 0.01, 0.02, 0.04, 0.08)
_READ_RETRY_BUDGET_SECONDS = 1.0
_READ_SEEN_LIMIT = 4096
_read_seen: set[str] = set()


def _remember_file(path) -> None:
    if len(_read_seen) >= _READ_SEEN_LIMIT:
        _read_seen.clear()
    _read_seen.add(os.path.normcase(os.path.abspath(path)))


def _forget_file(path) -> None:
    _read_seen.discard(os.path.normcase(os.path.abspath(path)))


def _retry_windows_read(path, operation):
    """Retry access to a known file during a Windows replacement gap."""
    if not _WINDOWS:
        return operation()
    key = os.path.normcase(os.path.abspath(path))
    deadline = time.monotonic() + _READ_RETRY_BUDGET_SECONDS
    failures = 0
    while True:
        try:
            result = operation()
        except FileNotFoundError as error:
            if key not in _read_seen:
                raise
            last_error = error
        except OSError as error:
            if getattr(error, "winerror", None) not in _RETRYABLE_WINERRORS:
                raise
            last_error = error
        else:
            _remember_file(path)
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if isinstance(last_error, FileNotFoundError):
                # Really gone (e.g. the task was deleted): stop waiting for it.
                _read_seen.discard(key)
            raise last_error
        delay = _READ_RETRY_DELAYS[min(failures, len(_READ_RETRY_DELAYS) - 1)]
        failures += 1
        time.sleep(min(delay, remaining))


def read_shared_text(path, encoding: str = "utf-8") -> str:
    """Read through temporary Windows sharing/replacement failures.

    Missing files are retried only after a successful read, stat or replacement
    in this process. Never-created files still fail immediately.
    """
    def read():
        with shared_text_reader(path, encoding) as stream:
            return stream.read()
    return _retry_windows_read(path, read)


def read_shared_bytes(path) -> bytes:
    """Read raw bytes with the same Windows sharing and retries as text."""
    def read():
        with _shared_reader(path, "rb") as stream:
            return stream.read()
    return _retry_windows_read(path, read)


def read_shared_bytes_or_none(path):
    """``read_shared_bytes``, with a file that is really absent as ``None``."""
    try:
        return read_shared_bytes(path)
    except FileNotFoundError:
        return None


def stat_shared(path):
    """Keep a replacement gap from being reported as a missing task."""
    return _retry_windows_read(path, Path(path).stat)
