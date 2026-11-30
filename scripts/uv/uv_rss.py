"""Resident-memory sampling without ``ps`` or ``psutil``.

The 0.8.5 inbox records that macOS may deny ``ps`` (it does under the harness
sandbox).  This module therefore uses the platform's own query:

* macOS  — ``libproc.proc_pidinfo(PROC_PIDTASKINFO)`` via ``ctypes``;
* Windows — ``psapi.GetProcessMemoryInfo`` via ``ctypes``;
* Linux  — ``/proc/<pid>/status`` ``VmRSS``.

Every path is read-only and needs no elevated permission for a process the same
user started.  When a platform query is unavailable the sampler says so instead
of inventing a number; ``resource.getrusage(RUSAGE_CHILDREN)`` is only a last
resort and is labelled ``peak`` (it is a high-water mark, not an idle reading).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import sys
import threading
import time
from pathlib import Path

_PAGE = 1024 * 1024


class _MacProcTaskInfo(ctypes.Structure):
    _fields_ = [
        ("pti_virtual_size", ctypes.c_uint64),
        ("pti_resident_size", ctypes.c_uint64),
        ("pti_total_user", ctypes.c_uint64),
        ("pti_total_system", ctypes.c_uint64),
        ("pti_threads_user", ctypes.c_uint64),
        ("pti_threads_system", ctypes.c_uint64),
        ("pti_policy", ctypes.c_int32),
        ("pti_faults", ctypes.c_int32),
        ("pti_pageins", ctypes.c_int32),
        ("pti_cow_faults", ctypes.c_int32),
        ("pti_messages_sent", ctypes.c_int32),
        ("pti_messages_received", ctypes.c_int32),
        ("pti_syscalls_mach", ctypes.c_int32),
        ("pti_syscalls_unix", ctypes.c_int32),
        ("pti_csw", ctypes.c_int32),
        ("pti_threadnum", ctypes.c_int32),
        ("pti_numrunning", ctypes.c_int32),
        ("pti_priority", ctypes.c_int32),
    ]


class _WindowsProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


_libproc = None
_mac_ready = False
_windows_ready = False
_windows_psapi = None


def _mac_rss_mb(pid: int) -> float | None:
    global _libproc, _mac_ready
    if not _mac_ready:
        _mac_ready = True
        try:
            name = ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib"
            _libproc = ctypes.CDLL(name)
            _libproc.proc_pidinfo.argtypes = [
                ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                ctypes.c_void_p, ctypes.c_int]
            _libproc.proc_pidinfo.restype = ctypes.c_int
        except OSError:
            _libproc = None
    if _libproc is None:
        return None
    info = _MacProcTaskInfo()
    written = _libproc.proc_pidinfo(
        int(pid), 4, 0, ctypes.byref(info), ctypes.sizeof(info))
    if written != ctypes.sizeof(info):
        return None
    return info.pti_resident_size / _PAGE


def _windows_rss_mb(pid: int) -> float | None:
    global _windows_ready, _windows_psapi
    if sys.platform != "win32":
        return None
    if not _windows_ready:
        _windows_ready = True
        try:
            _windows_psapi = ctypes.WinDLL("psapi")
            _windows_psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(_WindowsProcessMemoryCounters),
                ctypes.c_ulong]
            _windows_psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        except OSError:
            _windows_psapi = None
    if _windows_psapi is None:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000 | 0x0400, False, int(pid))  # QUERY_INFORMATION|VM_READ
    if not handle:
        return None
    try:
        counters = _WindowsProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if not _windows_psapi.GetProcessMemoryInfo(
                handle, ctypes.byref(counters), counters.cb):
            return None
        return counters.WorkingSetSize / _PAGE
    finally:
        kernel32.CloseHandle(handle)


def _linux_rss_mb(pid: int) -> float | None:
    try:
        for line in Path(f"/proc/{int(pid)}/status").read_text(
                encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        return None
    return None


def read_rss_mb(pid: int) -> float | None:
    """Resident set size of *pid* in MiB, or ``None`` when unavailable."""
    try:
        if sys.platform == "darwin":
            return _mac_rss_mb(pid)
        if sys.platform == "win32":
            return _windows_rss_mb(pid)
        return _linux_rss_mb(pid)
    except Exception:  # noqa: BLE001 - a sampler must never break the run
        return None


def method_name() -> str:
    if sys.platform == "darwin":
        return "libproc.proc_pidinfo"
    if sys.platform == "win32":
        return "psapi.GetProcessMemoryInfo"
    return "/proc/<pid>/status"


def peak_children_mb() -> float | None:
    """Last-resort high-water mark for waited children (POSIX only)."""
    try:
        import resource
    except ImportError:
        return None
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    value = float(usage.ru_maxrss)
    # macOS reports bytes; Linux reports KiB.
    return value / _PAGE if sys.platform == "darwin" else value / 1024.0


class RssSampler:
    """Poll a child's RSS in a daemon thread and keep the peak and the tail."""

    def __init__(self, pid: int, interval: float = 0.02) -> None:
        self.pid = int(pid)
        self.interval = max(0.005, float(interval))
        self.samples: list[float] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="uv-rss-sampler")
        self.error: str | None = None

    def start(self) -> "RssSampler":
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.is_set():
            value = read_rss_mb(self.pid)
            if value is not None:
                self.samples.append(value)
            time.sleep(self.interval)

    def stop(self) -> dict:
        self._stop.set()
        self._thread.join(timeout=2.0)
        return self.summary()

    def summary(self) -> dict:
        return {
            "method": method_name(),
            "samples": len(self.samples),
            "peak_mb": round(max(self.samples), 2) if self.samples else None,
            "last_mb": round(self.samples[-1], 2) if self.samples else None,
            "tail_mb": ([round(value, 2) for value in self.samples[-5:]]
                        if self.samples else []),
        }


def idle_rss_mb(pid: int, *, settle_seconds: float = 6.0,
                sample_seconds: float = 4.0,
                interval: float = 0.25) -> dict:
    """Wait for startup to settle, then take the median of an idle window."""
    import statistics

    deadline = time.monotonic() + max(0.0, settle_seconds)
    while time.monotonic() < deadline:
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    values: list[float] = []
    end = time.monotonic() + max(0.0, sample_seconds)
    while time.monotonic() < end:
        value = read_rss_mb(pid)
        if value is not None:
            values.append(value)
        time.sleep(interval)
    return {
        "method": method_name(),
        "samples": len(values),
        "median_mb": round(statistics.median(values), 2) if values else None,
        "min_mb": round(min(values), 2) if values else None,
        "max_mb": round(max(values), 2) if values else None,
        "values": [round(value, 2) for value in values],
    }


def pid_alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False
