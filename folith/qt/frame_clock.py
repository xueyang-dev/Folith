"""One frame clock for every transition, paced by the display.

``QVariantAnimation`` ticks every 16 ms whatever the screen does, so on a 60 Hz
display a frame is regularly shown twice, and a 120 Hz display gets half its
frames.  ``QWindow.requestUpdate()`` is Qt's cross-platform request for "the next
frame of this screen" (a display link on macOS).  A widget window repaints
completely when it receives that event, so the clock asks through a one-pixel
window of its own that is never shown.

The display link stops while a screen sleeps, and some platforms have none.  A
slow watchdog keeps running transitions moving then, so a layout waiting for a
transition to finish can never be left waiting.
"""
from __future__ import annotations

import atexit
import sys
import time

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtGui import QGuiApplication, QWindow
from shiboken6 import isValid

_HEADLESS = ("offscreen", "minimal")
_WATCHDOG_MS = 100
#: A late frame continues from where the picture stopped instead of jumping to
#: where it would have been: two 60 Hz frames is the largest visible step.
_LONGEST_STEP_S = 0.034


class _DisplayWindow(QWindow):
    def __init__(self, beat) -> None:
        super().__init__()
        self._beat = beat

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.UpdateRequest:
            self._beat()
            return True
        return super().event(event)


class FrameClock:
    """Calls ``step(seconds)`` on every registered client once per frame.

    A client returns whether it still has something moving.  With no client the
    clock is stopped completely: no timer, no display link.
    """

    def __init__(self) -> None:
        self._clients: list = []
        self._window: _DisplayWindow | None = None
        self._timer = QTimer()
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._timer_beat)
        self._last = 0.0
        self._last_beat = 0.0
        self._due = 0.0
        self._period = 1 / 60

    def add(self, client, widget=None) -> None:
        if client in self._clients:
            return
        self._clients.append(client)
        if len(self._clients) == 1:
            self._start(widget)

    def active(self) -> bool:
        return bool(self._clients)

    def _start(self, widget) -> None:
        screen = widget.screen() if widget is not None else None
        screen = screen or QGuiApplication.primaryScreen()
        rate = screen.refreshRate() if screen is not None else 60.0
        self._period = 1 / (rate if rate and rate > 1 else 60.0)
        # The first step covers one frame, not the work that led up to it.
        self._last = self._last_beat = self._due = 0.0
        if QGuiApplication.platformName() in _HEADLESS or screen is None:
            self._timer.start(max(1, round(self._period * 1000)))
            return
        if self._window is None:
            self._window = _DisplayWindow(self._display_beat)
            self._window.resize(1, 1)
        if self._window.screen() is not screen:
            self._window.setScreen(screen)
        self._window.create()
        self._timer.start(_WATCHDOG_MS)
        self._window.requestUpdate()

    def _display_beat(self) -> None:
        if not self._clients:
            return
        # A platform without a display link answers after a few milliseconds;
        # keep to the rate of the screen then.  A real one is never early enough
        # to be turned away.
        now = time.perf_counter()
        if now >= self._due - 0.4 * self._period:
            self._due = max(self._due, now - self._period) + self._period
            self.beat()
        if self._clients and self._window is not None:
            self._window.requestUpdate()

    def _timer_beat(self) -> None:
        if self._timer.interval() == _WATCHDOG_MS \
                and time.perf_counter() - self._last_beat < _WATCHDOG_MS / 1000:
            return
        self.beat()

    def beat(self, seconds: float | None = None) -> None:
        """Advance one frame (``seconds`` overrides the measured time)."""
        now = time.perf_counter()
        if seconds is None:
            seconds = min(now - self._last, _LONGEST_STEP_S) if self._last else self._period
        self._last = self._last_beat = now
        for client in list(self._clients):
            try:
                moving = isValid(client) and client.step(seconds)
            except Exception:  # noqa: BLE001 - one broken view must not stop the others
                sys.excepthook(*sys.exc_info())
                moving = False
            if not moving and client in self._clients:
                self._clients.remove(client)
        if not self._clients:
            self._timer.stop()

    def dispose(self) -> None:
        """Release the native window while the application still exists."""
        self._clients.clear()
        if isValid(self._timer):
            self._timer.stop()
        window, self._window = self._window, None
        if window is not None and isValid(window):
            window.destroy()


_clock: FrameClock | None = None


def clock() -> FrameClock:
    global _clock
    if _clock is None or not isValid(_clock._timer):
        _clock = FrameClock()
        app = QGuiApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(_dispose)
    return _clock


def _dispose() -> None:
    global _clock
    current, _clock = _clock, None
    if current is not None:
        current.dispose()


atexit.register(_dispose)
