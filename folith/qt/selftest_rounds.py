"""Repeatable long-run driver for the scripted frozen-package flow.

``--selftest-rounds N`` asks the *frozen application itself* to run the real
``--selftest`` flow N times in fresh processes, over the same isolated data
directory, and to write one aggregate report.  This is the entry point the
nightly frozen stress job uses: before it existed, a repeat run had to be
assembled from source-tree probes (C-71), so no CI job could exercise a
packaged artifact more than once.

Each round is a separate process: the product's single-instance lock, the
window's own exit path and file-system leftovers must all be exercised again,
which is exactly what a repeated run is meant to catch.  A failed round never
prevents the following one from running, so the aggregate report says how many
rounds actually failed rather than stopping at the first one.
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

RoundRunner = Callable[[int, Path, list[str], dict[str, str]], tuple[int, dict | None, str]]


#: Every path a scripted run must own.  ``--selftest-rounds`` sets these before
#: any child starts (and before ``core`` is imported in the in-process mode), so
#: the saved QSettings location, the provider config with its API keys, logs and
#: the single-instance record all live under the run's own output directory.
ISOLATION_ENVS = {
    "data": "FOLITH_DESKTOP_DATA_DIR",
    "logs": "FOLITH_DESKTOP_LOG_DIR",
    "output": "FOLITH_OUTPUT_DIR",
    "settings": "FOLITH_QT_SETTINGS_DIR",
}


def isolated_directories(out_dir: Path) -> dict[str, Path]:
    """Absolute, per-run directories.  Never derived from the user profile."""
    base = Path(out_dir).expanduser().resolve()
    dirs = {
        "out": base,
        "data": base / "data",
        "logs": base / "logs",
        "settings": base / "settings",
    }
    for directory in dirs.values():
        directory.mkdir(parents=True, exist_ok=True)
    return dirs


def isolation_env(dirs: dict[str, Path]) -> dict[str, str]:
    return {
        ISOLATION_ENVS["data"]: str(dirs["data"]),
        ISOLATION_ENVS["logs"]: str(dirs["logs"]),
        ISOLATION_ENVS["output"]: str(dirs["data"]),
        ISOLATION_ENVS["settings"]: str(dirs["settings"]),
        "FOLITH_QT_NONINTERACTIVE": "1",
        "FOLITH_EXIT_FORCE_PROMPT": "0",
    }


def force_isolation(target: dict[str, str], dirs: dict[str, Path]) -> None:
    """Pin every config-bearing environment variable to the run's own dirs."""
    target.update(isolation_env(dirs))


#: ``PROCESS_MEMORY_COUNTERS`` in the order Windows defines it.  It is
#: declared at module scope so a cross-platform test can pin the full layout:
#: the Windows reader previously omitted ``QuotaPeakNonPagedPoolUsage``,
#: reported a 64-byte struct where Windows expects 72, and silently returned
#: None (frozen rounds then failed "rss was not measured").
class _WindowsMemoryCounters(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint32),
                ("PageFaultCount", ctypes.c_uint32),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t)]



def current_rss_mb() -> float | None:
    """RSS of this process in MB, or None where the platform refuses the read.

    Mirrors ``scripts/runtime_baseline_runner.current_rss_mb`` but stays inside
    the shipped package so a frozen build can sample itself without the source
    tree.  A missing sample is reported as null; it is never replaced by a
    guessed zero.  On a platform where the current-RSS query is refused, the
    peak RSS from ``getrusage`` is used and labelled as a peak by the sampler.
    """
    if sys.platform.startswith("linux"):
        try:
            pages = int(Path("/proc/self/statm").read_text(encoding="utf-8").split()[1])
            return pages * (os.sysconf("SC_PAGE_SIZE") / (1024.0 * 1024.0))
        except (OSError, ValueError, IndexError):
            pass
    elif sys.platform == "darwin":
        try:
            from .. import subprocess_bounds

            out = subprocess_bounds.run_bounded(
                ["ps", "-o", "rss=", "-p", str(os.getpid())],
                capture_output=True, text=True, timeout=5)
            return int(out.stdout.strip()) / 1024.0
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    elif sys.platform == "win32":
        try:
            from ctypes import wintypes

            # GetProcessMemoryInfo lives in psapi.dll, not kernel32: calling
            # it on kernel32 raised AttributeError here, so Windows rounds
            # silently reported "RSS not measured" (CX-104).
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            kernel32.GetCurrentProcess.argtypes = []
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(_WindowsMemoryCounters),
                wintypes.DWORD]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            counters = _WindowsMemoryCounters()
            counters.cb = ctypes.sizeof(_WindowsMemoryCounters)
            ok = psapi.GetProcessMemoryInfo(
                kernel32.GetCurrentProcess(), ctypes.byref(counters),
                wintypes.DWORD(counters.cb))
            if ok:
                return round(counters.WorkingSetSize / (1024.0 * 1024.0), 2)
        except Exception:  # noqa: BLE001 - an unsupported platform reports null
            pass
    try:
        import resource

        peak = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if sys.platform in ("darwin", "win32"):
            return peak / (1024.0 * 1024.0)
        return peak / 1024.0
    except (OSError, ValueError, ImportError):
        return None


class RssSampler:
    """Sample this process's RSS while the same GUI runs several rounds."""

    def __init__(self, interval_s: float = 5.0) -> None:
        self.interval_s = interval_s
        self.samples: list[dict[str, float]] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "RssSampler":
        self.sample("start")
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            self.sample("tick")

    def sample(self, label: str) -> None:
        value = current_rss_mb()
        if value is not None:
            self.samples.append({"at": round(time.time(), 3),
                                 "label": label, "rss_mb": round(value, 2)})

    def __exit__(self, *exc_info) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self.sample("end")

    def payload(self) -> dict[str, Any]:
        values = [item["rss_mb"] for item in self.samples]
        return {
            "measured": bool(values),
            "interval_s": self.interval_s,
            "samples": self.samples,
            "first_mb": values[0] if values else None,
            "last_mb": values[-1] if values else None,
            "growth_mb": round(values[-1] - values[0], 2) if len(values) > 1 else None,
            "note": ("same GUI process across all rounds; on platforms where "
                     "current RSS is refused, samples are peak RSS via getrusage"),
        }


#: The driver points this at a file inside the run's output directory.  A
#: windowed frozen build can have no stdout/stderr at all (#898), so the
#: per-round progress line must not depend on a console stream.
PROGRESS_ENV = "FOLITH_QT_SELFTEST_PROGRESS"


def print_round_start(number: int, rounds: int) -> None:
    """Announce a round before it starts, to a progress file and stdout.

    #898: a frozen windowed build can hang inside a round, and it may have no
    ``sys.stdout`` to print to.  The driver sets :data:`PROGRESS_ENV` and tails
    that file into the CI log; the driver also splits it into ``round-<nn>.log``
    so a hang names its round without reading the application's stdout.
    """
    line = f"selftest-rounds: round {number}/{rounds} start pid={os.getpid()}"
    progress = os.environ.get(PROGRESS_ENV)
    if progress:
        try:
            with open(progress, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
        except OSError:
            # The file is diagnostic; never stop a round because it is missing.
            pass
    try:
        print(line, flush=True)
    except (AttributeError, OSError, ValueError):
        # A windowed frozen build may have no console stream at all.
        pass


def write_summary(summary: dict[str, Any], report_path: Path | None) -> None:
    """Persist one aggregate report and print an ASCII console copy."""
    text = json.dumps(summary, ensure_ascii=False, indent=2, default=str)
    if report_path is not None:
        report_path = Path(report_path).expanduser().resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(text + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=True, default=str), flush=True)


def round_command(base_argv: list[str]) -> list[str]:
    """Command for one round, in a source checkout or in a frozen bundle.

    In a frozen bundle ``sys.executable`` *is* the application binary, so no
    script path is needed.  In a source checkout the driver is reached through
    Python, so the entry script has to be passed explicitly; using
    ``folith.qt.app`` as a module keeps it independent of the checkout's cwd.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable]
    # An absolute script path keeps the child working from its isolated round
    # directory: ``python -m folith.qt`` would resolve modules from that cwd.
    root = Path(__file__).resolve().parents[2]
    return [sys.executable, str(root / "qt_client.py")]


def _default_round(number: int, round_dir: Path, argv: list[str],
                   env: dict[str, str], command_prefix: list[str] | None = None
                   ) -> tuple[int, dict | None, str]:
    round_dir.mkdir(parents=True, exist_ok=True)
    result = round_dir / "report.json"
    prefix = command_prefix or round_command(argv)
    command = [*prefix, *argv,
               "--selftest-round", str(number), "--result", str(result)]
    if "--selftest" in argv and "--selftest-fixture" in argv:
        # CX-109: a spawned child must import fresh bytes.  The product
        # de-duplicates identical documents, so round two otherwise reopens
        # round one's finished job and only sends a review request.
        command += ["--selftest-fixture-salt", f"round-{number:02d}"]
    # Each spawned round owns its data/log/settings root as well: no leftover
    # job from a previous round can be mistaken for this round's import.
    child_env = dict(env)
    round_data = round_dir / "data"
    round_settings = round_dir / "settings"
    round_data.mkdir(parents=True, exist_ok=True)
    round_settings.mkdir(parents=True, exist_ok=True)
    child_env[ISOLATION_ENVS["data"]] = str(round_data)
    child_env[ISOLATION_ENVS["output"]] = str(round_data)
    child_env[ISOLATION_ENVS["settings"]] = str(round_settings)
    completed = None
    error_tail = ""
    try:
        from .. import subprocess_bounds

        # A hung round must never hang the nightly job: the bounded runner
        # kills the whole process tree after the timeout.
        timeout = float(os.environ.get("FOLITH_QT_SELFTEST_ROUND_TIMEOUT") or 1800)
        completed = subprocess_bounds.run_bounded(
            command, cwd=str(round_dir), env=child_env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout)
        tail = "\n".join((completed.stderr or "").splitlines()[-20:])
    except subprocess.TimeoutExpired as exc:
        error_tail = f"round timed out after {exc.timeout}s"
    except Exception as exc:  # noqa: BLE001 - a failed round must be recorded
        error_tail = f"{type(exc).__name__}: {exc}"
    payload = None
    if result.is_file():
        try:
            loaded = json.loads(result.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload = loaded
        except ValueError:
            pass
    tail = error_tail or tail
    return (completed.returncode if completed is not None else -1), payload, tail


def run_rounds(*, rounds: int, out_dir: Path, argv: list[str],
               env: dict[str, str] | None = None,
               invoke_round: RoundRunner | None = None,
               report_path: Path | None = None,
               command_prefix: list[str] | None = None) -> dict[str, Any]:
    """Run ``rounds`` independent selftests and write the aggregate report.

    ``invoke_round`` is injectable so the aggregation can be tested without a
    Qt window, a model endpoint or a frozen artifact.  The production runner
    uses :func:`_default_round`.
    """
    if rounds < 1:
        raise ValueError("--selftest-rounds 至少是 1")
    dirs = isolated_directories(out_dir)
    out_dir = dirs["out"]
    child_env = dict(os.environ if env is None else env)
    # The rounds own their data/log/settings paths: nothing may read the saved
    # data-dir preference or the real provider_config.json (with its keys).
    force_isolation(child_env, dirs)
    # A driver that was itself launched as a round must not recurse.
    child_env.pop("FOLITH_QT_SELFTEST_ROUND", None)
    if report_path is not None:
        report_path = Path(report_path).expanduser().resolve()

    started = time.time()
    records: list[dict[str, Any]] = []
    runner = invoke_round or (
        lambda number, round_dir, child_argv, child_env: _default_round(
            number, round_dir, child_argv, child_env, command_prefix))
    for number in range(1, rounds + 1):
        round_dir = out_dir / f"round-{number:02d}"
        child = dict(child_env)
        child["FOLITH_QT_SELFTEST_ROUND"] = str(number)
        print_round_start(number, rounds)
        round_started = time.monotonic()
        exit_code, payload, tail = runner(number, round_dir, list(argv), child)
        row: dict[str, Any] = {
            "round": number,
            "exit_code": exit_code,
            "duration_s": round(time.monotonic() - round_started, 3),
            "report": str(round_dir / "report.json"),
            "ok": bool(exit_code == 0 and payload and payload.get("ok")),
            "steps": len((payload or {}).get("steps") or []),
        }
        if not row["ok"]:
            row["error"] = (payload or {}).get("error") or f"exit_code={exit_code}"
            if tail:
                row["stderr_tail"] = tail
        records.append(row)

    finished = time.time()
    failed = [row["round"] for row in records if not row["ok"]]
    summary: dict[str, Any] = {
        "ok": not failed,
        "mode": "selftest-rounds",
        "rounds_mode": "spawn",
        "isolation": {key: str(value) for key, value in dirs.items()},
        "rounds": rounds,
        "passed": rounds - len(failed),
        "failed": len(failed),
        "failed_rounds": failed,
        "rounds_detail": records,
        "started_at": started,
        "finished_at": finished,
        "duration_s": round(finished - started, 3),
    }
    write_summary(summary, report_path)
    return summary


def run_rounds_in_process(*, rounds: int, out_dir: Path, report_path: Path,
                          factory, adapter, timeout: float,
                          fixtures: list[Path] | None = None,
                          fixture_kind: str | None = None,
                          rss_interval_s: float = 5.0,
                          screenshot: str | None = None) -> dict[str, Any]:
    """Run N flows in ONE GUI process and sample that process's RSS.

    ``factory(round_number)`` returns a fresh ``MainWindow`` for a round.  The
    application object is created once by the caller; the round reports and the
    aggregate stay on disk even when a round fails.  This is the #653
    same-process counterpart of :func:`run_rounds`: the process (and its
    QApplication) is identical across rounds, so a leak that only appears after
    a previous round's window closed is visible in the RSS samples.

    CX-104: when ``fixture_kind`` is given, every round builds its OWN fixture
    bytes (``selftest.build_fixtures(..., salt=...)``).  Reusing one file would
    let the product de-duplicate the import and reopen the first finished task:
    later rounds then only sent a review request, never a translation request.
    """
    if rounds < 1:
        raise ValueError("--selftest-rounds 至少是 1")
    from PySide6.QtCore import QCoreApplication, QEvent

    dirs = isolated_directories(out_dir)
    report_path = Path(report_path).expanduser().resolve()
    started = time.time()
    records: list[dict[str, Any]] = []
    with RssSampler(interval_s=rss_interval_s) as sampler:
        for number in range(1, rounds + 1):
            round_dir = dirs["out"] / f"round-{number:02d}"
            round_dir.mkdir(parents=True, exist_ok=True)
            print_round_start(number, rounds)
            round_started = time.monotonic()
            window = None
            round_fixtures: list[Path] = []
            try:
                window = factory(number)
                window.show()
                from . import selftest

                flow = selftest.Flow(window, _app(), out_dir=round_dir,
                                     timeout=timeout, screenshot=screenshot)
                round_fixtures = (
                    selftest.build_fixtures(round_dir, fixture_kind,
                                            salt=f"round-{number:02d}")
                    if fixture_kind else list(fixtures or []))
                payload = flow.run(adapter, adapter.core, round_fixtures)
                payload["round"] = number
                selftest.write_report(payload, str(round_dir / "report.json"))
                ok = bool(payload.get("ok"))
                error = payload.get("error")
            except Exception as exc:  # noqa: BLE001 - the report is the evidence
                ok, error = False, f"{type(exc).__name__}: {exc}"
            finally:
                if window is not None:
                    try:
                        window.deleteLater()
                    except RuntimeError:  # Qt already destroyed the window.
                        pass
                    # Flow pumps processEvents() without app.exec(), so Qt will
                    # otherwise retain each closed window into the next round.
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                sampler.sample(f"round-{number:02d}-end")
            row: dict[str, Any] = {
                "round": number,
                "exit_code": 0 if ok else 1,
                "duration_s": round(time.monotonic() - round_started, 3),
                "report": str(round_dir / "report.json"),
                "fixtures": [str(item) for item in round_fixtures],
                "ok": ok,
            }
            if not ok:
                row["error"] = error or "round failed"
            records.append(row)
    finished = time.time()
    failed = [row["round"] for row in records if not row["ok"]]
    summary: dict[str, Any] = {
        "ok": not failed,
        "mode": "selftest-rounds",
        "rounds_mode": "in-process",
        "same_gui_process": True,
        "rss": sampler.payload(),
        "isolation": {key: str(value) for key, value in dirs.items()},
        "rounds": rounds,
        "passed": rounds - len(failed),
        "failed": len(failed),
        "failed_rounds": failed,
        "rounds_detail": records,
        "started_at": started,
        "finished_at": finished,
        "duration_s": round(finished - started, 3),
    }
    write_summary(summary, report_path)
    return summary


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance()
