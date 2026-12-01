"""Qt pulse producer; evidence collection belongs to an independent process."""
from __future__ import annotations

import atexit
import contextlib
import faulthandler
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from PySide6.QtCore import QTimer, qVersion

from folith.desktop.ui_watchdog import TIMEOUT_SECONDS, _write_report, _now
from folith.qt.jank_monitor import (
    JankMonitor,
    gui_stack_getter,
    jank_monitor_enabled,
    other_threads_getter,
)


class UiHealthMonitor:
    def __init__(self, app, window, paths, *, timeout=TIMEOUT_SECONDS, identity=None):
        self.app, self.window, self.paths = app, window, paths
        self.timeout = timeout
        self.identity = {key: (identity or {}).get(key, "")
                         for key in ("app_version", "build_id")}
        self.process = None
        self.jank = None
        self._trace_api = None
        self.timer = QTimer(app)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.pulse)
        self.directory: Path | None = None
        self._stacks = self._crashes = None
        # #104: the Windows stack dump is driven by this process's own thread.
        # The previous design re-armed `faulthandler.dump_traceback_later(timeout)`
        # on every 1 s pulse; on Windows the first fire crashed the process at
        # exactly that offset (30 s by default, 90 s when the interval was 90 s,
        # and 0 crashes in 8/8 runs with the timer disabled).
        self._stack_lock = threading.Lock()
        self._last_pulse_at = time.monotonic()
        self._dump_stop = threading.Event()
        self._dump_thread: "threading.Thread | None" = None

    def start(self):
        # The stall sampler is independent of the out-of-process watchdog, so it
        # starts first: a watchdog that cannot launch must not also remove the
        # only 100 ms-level responsiveness measurement we have.
        self._start_jank()
        root = self.paths.log_dir / "ui-health"
        root.mkdir(parents=True, exist_ok=True)
        self.directory = Path(tempfile.mkdtemp(prefix="session-", dir=root))
        # Five runs are enough to retain the failed run across a restart.
        previous = sorted((p for p in root.glob("session-*") if p != self.directory),
                          key=lambda p: p.stat().st_mtime, reverse=True)
        for old in previous[4:]:
            shutil.rmtree(old, ignore_errors=True)
        self._stacks = (self.directory / "python-stacks.log").open("ab")
        self._crashes = (self.directory / "crash-stacks.log").open("ab")
        faulthandler.enable(self._crashes, all_threads=True)
        if sys.platform != "win32":
            faulthandler.register(signal.SIGUSR2, self._stacks, all_threads=True)
        else:
            # Windows has no faulthandler.register, so this process keeps its own
            # dump thread (see _dump_watch for the documented GIL limit).
            self._dump_thread = threading.Thread(
                target=self._dump_watch, name="FolithUiHealthDump", daemon=True)
            self._dump_thread.start()
        arguments = ["--ui-watchdog", str(os.getpid()), str(self.directory),
                     str(self.paths.data_dir), str(self.timeout)]
        command = ([sys.executable] if getattr(sys, "frozen", False)
                   else [sys.executable, "-m", "folith.qt"]) + arguments
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self._crashes,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}),
        )
        atexit.register(self.stop)
        self.app.aboutToQuit.connect(self.stop)
        self.pulse()
        self.timer.start()

    def _start_jank(self):
        """Start the GUI stall sampler and publish it to the trace engine.

        It owns its own ``QTimer`` (25 ms) instead of riding the 1 s heartbeat:
        a 1 s pulse quantises every measurement to 1 s and cannot resolve the
        100 ms threshold at all.  The heartbeat still carries the counters, so
        an incident report says what the last-known stall state was.

        Idempotent: a repeated ``start()`` (tests rebuild the monitor) must not
        leave a second sampler running — it would double-count every stall and
        leak its watcher thread.
        """
        if self.jank is not None:
            return self.jank
        monitor = JankMonitor(enabled=jank_monitor_enabled(),
                                  stack_getter=gui_stack_getter(),
                                  threads_getter=other_threads_getter())
        try:
            monitor.start()
        except Exception:  # a measurement must never prevent the app from starting
            monitor.stop()
            return None
        self.jank = monitor
        try:
            from folith import trace as trace_api

            trace_api.register_gui_stall_source(monitor)
            self._trace_api = trace_api
        except Exception:
            self._trace_api = None
        return monitor

    def _stop_jank(self):
        monitor, self.jank = self.jank, None
        api, self._trace_api = self._trace_api, None
        if monitor is None:
            return
        if api is not None:
            with contextlib.suppress(Exception):
                api.unregister_gui_stall_source(monitor)
        with contextlib.suppress(Exception):
            monitor.stop()

    def pulse(self):
        self._last_pulse_at = time.monotonic()
        if self.process is None:
            return
        if self.process.poll() is not None:
            self.timer.stop()
            self._observer_failed()
            return
        state = self.window._cached_state
        snapshot = {
            "gui_pulse_at": _now(), "heartbeat_timeout_seconds": self.timeout,
            "job_id": self.window._current_job_id,
            "committed_pairs": len(state.get("pairs") or []),
            "background_tasks": len(self.window.runner._running),
            "qt_version": qVersion(), "python_version": sys.version.split()[0],
            "platform": self.app.platformName(),
            "serial_raster": os.environ.get("QT_NO_GUI_THREADPOOL") == "1",
            "gui_jank": self.jank.snapshot() if self.jank is not None else None,
            **self.identity,
        }
        if sys.platform == "win32":
            snapshot["window_handle"] = int(self.window.winId())
        try:
            self.process.stdin.write((json.dumps(snapshot) + "\n").encode())
            self.process.stdin.flush()
        except (OSError, ValueError):
            self.timer.stop()
            self._observer_failed()


    def _dump_watch(self) -> None:
        """Dump all-thread Python stacks whenever the GUI goes silent.

        The old implementation re-armed a native `dump_traceback_later` timer on
        every pulse; on Windows its first fire crashed the process at that exact
        offset (#104: 30 s default, ~86-90 s with the interval moved to 90 s,
        0/8 crashes with it disabled).  A plain thread cannot take the GIL while
        a C extension holds it, so a stall that never releases the GIL is
        covered only by the child watchdog's incident report on Windows — that
        is a deliberate trade for not crashing the process.
        """
        while not self._dump_stop.wait(0.5):
            self._dump_once_if_stalled()

    def _dump_once_if_stalled(self, now: "float | None" = None) -> bool:
        """Write one stack snapshot if the last pulse is older than the timeout.

        Returns True only when a dump was written, so callers/tests can tell a
        healthy window from a stalled one; writes are serialised with the pulse
        path and the file rotation.
        """
        moment = time.monotonic() if now is None else now
        with self._stack_lock:
            if self._stacks is None:
                return False
            if moment - self._last_pulse_at < self.timeout:
                return False
            try:
                if self._stacks.tell() > 1024 * 1024:
                    self._stacks.seek(0)
                    self._stacks.truncate()
                faulthandler.dump_traceback(file=self._stacks, all_threads=True)
                self._stacks.flush()
            except (OSError, ValueError, RuntimeError):
                return False
            # One snapshot per silent window: a still-stalled process must not
            # rewrite the same file twice per timeout.
            self._last_pulse_at = moment
            return True

    def _observer_failed(self):
        # The observer is gone, so no pulse will arrive again; the dump thread
        # must not treat that silence as a UI stall and dump forever.
        self._dump_stop.set()
        with contextlib.suppress(OSError):
            _write_report(self.directory, {
                "status": "observer_failed", "detected_at": _now(),
                "evidence": "watchdog_channel_closed",
            })

    def stop(self):
        self.timer.stop()
        self._stop_jank()
        process, self.process = self.process, None
        if process is not None:
            if process.stdin is not None:
                with contextlib.suppress(OSError):
                    process.stdin.write(b'{"event":"stop"}\n')
                    process.stdin.flush()
                with contextlib.suppress(OSError):
                    process.stdin.close()
            try:
                process.wait(timeout=.2)
            except subprocess.TimeoutExpired:
                process.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=1)
        if sys.platform == "win32":
            self._dump_stop.set()
            dump_thread, self._dump_thread = self._dump_thread, None
            if dump_thread is not None and dump_thread is not threading.current_thread():
                dump_thread.join(timeout=1.0)
        elif self._stacks is not None:
            faulthandler.unregister(signal.SIGUSR2)
        if self._crashes is not None:
            faulthandler.disable()
        for stream in (self._stacks, self._crashes):
            if stream is not None:
                stream.close()
        self._stacks = self._crashes = None
