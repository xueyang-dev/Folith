"""Motion preferences for the Qt client.

Preferences and interruptible transitions for the Qt client. Every animated
widget asks :func:`reduced` instead of reading settings itself.

Qt 6.11 exposes no reduce-motion hint (``QStyleHints.accessibility()`` only has
the contrast preference). The OS read lives in :mod:`folith.qt.platform_motion`:
macOS ``NSWorkspace``, Windows ``SPI_GETCLIENTAREAANIMATION``.
"""
from __future__ import annotations

import os
import sys
import time

from PySide6.QtCore import QEasingCurve, QObject, QPoint, Qt
from PySide6.QtWidgets import QGraphicsEffect, QWidget
from shiboken6 import isValid

from . import frame_clock, platform_motion

#: How long each kind of movement takes to come to rest, in milliseconds.
DURATION = {"select": 160, "local": 200, "panel": 300, "view": 360, "fade": 180,
            "body": 240, "source": 320, "progress": 280, "popover": 240, "popover-close": 140,
            "save": 400, "studio-action": 1000}
#: Kinds that follow a fixed curve. Everything else is a critically damped
#: spring: it never overshoots on its own, and it can be redirected at any
#: moment without a visible change of speed.
EASING = {"save": QEasingCurve.Type.OutCubic,
          "studio-action": QEasingCurve.Type.Linear}
#: ``frequency * duration`` for a spring: it is within 0.3 % of the end then.
_SPRING_REST = 8.0
_SETTLED = 0.002

#: Re-read the system setting at most this often (it can change while running).
_SYSTEM_TTL_S = 5.0
_cache: dict = {"at": 0.0, "value": False}


def _system_reduce_motion() -> bool:
    now = time.monotonic()
    if now - _cache["at"] > _SYSTEM_TTL_S:
        _cache["value"] = platform_motion.system_reduce_motion()
        _cache["at"] = now
    return bool(_cache["value"])


def reduced() -> bool:
    """Whether animations should jump straight to their end state.

    In order: ``FOLITH_REDUCE_MOTION`` (1/0; also lets probes run animations),
    scripted and offscreen runs (deterministic: always reduced), then the OS
    setting.  An in-app switch is added with the settings window (P5); until a
    screen can write it, no stored preference is consulted -- otherwise tests
    and scripts would silently depend on the developer's real QSettings.
    """
    forced = os.environ.get("FOLITH_REDUCE_MOTION")
    if forced is not None and forced.strip() != "":
        return forced.strip() not in ("0", "false", "no")
    if os.environ.get("FOLITH_QT_NONINTERACTIVE") == "1" \
            or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return True
    return _system_reduce_motion()


_transparency_cache = {"at": 0.0, "value": False}


def reduced_transparency() -> bool:
    forced = os.environ.get("FOLITH_REDUCE_TRANSPARENCY")
    if forced is not None:
        return forced.strip() not in ("0", "false", "no")
    if sys.platform != "darwin":
        return False
    now = time.monotonic()
    if now - _transparency_cache["at"] > _SYSTEM_TTL_S:
        _transparency_cache.update(
            at=now, value=platform_motion.system_reduce_transparency())
    return bool(_transparency_cache["value"])


class _Run:
    """One value on its way to ``end``."""

    def __init__(self, start, end, velocity, kind, setter, finished, shown) -> None:
        self.start, self.end = float(start), float(end)
        self.value, self.velocity = float(start), float(velocity)
        self.setter, self.finished, self.shown = setter, finished, shown
        self.seconds = DURATION[kind] / 1000
        self.elapsed = 0.0
        self.curve = QEasingCurve(EASING[kind]) if kind in EASING else None

    def advance(self, seconds: float) -> bool:
        """Move by ``seconds``; False once the value has come to rest."""
        self.elapsed += seconds
        if self.curve is not None:
            progress = min(1.0, self.elapsed / self.seconds)
            self.value = self.start + (self.end - self.start) * self.curve.valueForProgress(progress)
            return progress < 1.0
        # Critically damped spring, solved exactly: the result does not depend
        # on how the time was cut into frames.
        frequency = _SPRING_REST / self.seconds
        away = self.value - self.end
        drift = (self.velocity + frequency * away) * seconds
        decay = pow(2.718281828459045, -frequency * seconds)
        self.velocity = (self.velocity - frequency * drift) * decay
        self.value = self.end + (away + drift) * decay
        limit = _SETTLED * max(abs(self.end - self.start), 1e-9)
        return (abs(self.value - self.end) > limit
                or abs(self.velocity) > 4 * limit * frequency)


class Motion(QObject):
    """Transitions owned by a widget, one per key, all on the shared clock.

    Asking for a new destination while a key is moving redirects it: called with
    the current value as ``start`` it keeps its speed, so a reversal slows down,
    turns and comes back.  Nothing is queued.  Only the latest request completes;
    a replaced one cannot restore a stale layout.

    There is deliberately no event filter on the owner: a filter is still called
    while the owner is being destroyed.  Each frame looks at the owner instead.
    A transition whose owner was hidden jumps to its end.
    """

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._active: dict[str, _Run] = {}
        self._widget = parent if isinstance(parent, QWidget) else None

    def _hidden(self, run: _Run) -> bool:
        return run.shown and not (isValid(self._widget) and self._widget.isVisible())

    def stop(self, key: str) -> None:
        self._active.pop(key, None)

    def stop_all(self, *, finalize: bool = False) -> None:
        """Stop everything; optionally jump to the final state."""
        for key in list(self._active):
            run = self._active.pop(key, None)
            if run is not None and finalize:
                self._complete(run)

    def _complete(self, run: _Run) -> None:
        run.setter(run.end)
        if run.finished is not None:
            run.finished()

    def finish(self, key: str) -> None:
        """Jump to the final state now (a resize, a page that must be ready)."""
        run = self._active.pop(key, None)
        if run is not None:
            self._complete(run)

    def running(self, key: str) -> bool:
        run = self._active.get(key)
        if run is not None and self._hidden(run):
            self.finish(key)
        return key in self._active

    def velocity(self, key: str) -> float:
        run = self._active.get(key)
        return run.velocity if run is not None else 0.0

    def redirect(self, key: str, velocity: float) -> None:
        """Give a running transition the speed of the one it took over from."""
        run = self._active.get(key)
        if run is not None:
            run.velocity = velocity

    def animate(self, key: str, start: float, end: float, setter, *,
                kind: str = "panel", finished=None, velocity: float | None = None) -> None:
        previous = self._active.pop(key, None)
        if velocity is None:
            velocity = 0.0
            if previous is not None and abs(previous.value - start) <= 1e-6 + abs(start) * 1e-6:
                velocity = previous.velocity
        if (start == end and not velocity) or reduced():
            setter(end)
            if finished is not None:
                finished()
            return
        shown = self._widget is not None and self._widget.isVisible()
        self._active[key] = _Run(start, end, velocity, kind, setter, finished, shown)
        setter(start)
        if key in self._active:
            frame_clock.clock().add(self, self._widget)

    def step(self, seconds: float) -> bool:
        """One frame of the shared clock."""
        for key, run in list(self._active.items()):
            if self._active.get(key) is not run:
                continue  # replaced by an earlier key of this same frame
            if self._hidden(run) or not run.advance(seconds):
                self.finish(key)
            else:
                run.setter(run.value)
        return bool(self._active)

    def reveal(self, key: str, widget, *, kind: str = "view", travel: int = 8) -> None:
        """Reveal a view at its final layout; do not move its input geometry.

        ``travel=0`` only fades: text that is about to be read stays in place.
        """
        effect = widget.graphicsEffect()
        if not isinstance(effect, RevealEffect):
            effect = RevealEffect(widget)
            widget.setGraphicsEffect(effect)
        effect.travel = travel
        self.animate(key, 0.0, 1.0, effect.set_fraction, kind=kind,
                     finished=lambda: _remove_effect(widget, effect))

    def nod(self, key: str, widget) -> None:
        effect = widget.graphicsEffect()
        if not isinstance(effect, NodEffect):
            effect = NodEffect(widget)
            widget.setGraphicsEffect(effect)
        self.animate(key, 0.0, 1.0, effect.set_fraction, kind="popover",
                     finished=lambda: _remove_effect(widget, effect))


def _remove_effect(widget, effect) -> None:
    """A finished transition leaves nothing behind: a disabled effect that stays
    installed still routes the widget's painting through the effect machinery,
    and nests with the cards' own drop shadows."""
    if widget.graphicsEffect() is effect:
        widget.setGraphicsEffect(None)  # Qt deletes the effect


class RevealEffect(QGraphicsEffect):
    """A fade with a short slide, drawn from one rendering of the widget."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.fraction = 1.0
        self.travel = 8

    def set_fraction(self, value: float) -> None:
        self.fraction = value
        self.update()

    def transform(self, painter) -> None:
        painter.setOpacity(max(0.0, min(1.0, self.fraction)))
        rtl = self.parent().layoutDirection() == Qt.LayoutDirection.RightToLeft
        painter.translate((-1 if rtl else 1) * self.travel * (1 - self.fraction), 0)

    def draw(self, painter) -> None:
        # sourcePixmap() keeps its rendering until the widget itself changes, so
        # a frame copies pixels instead of painting the whole subtree again.
        offset = QPoint()
        pixmap = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates, offset,
                                   QGraphicsEffect.PixmapPadMode.NoPad)
        painter.save()
        self.transform(painter)
        painter.drawPixmap(offset, pixmap)
        painter.restore()


class NodEffect(RevealEffect):
    def transform(self, painter) -> None:
        center = self.parent().rect().center()
        scale = 1 - .06 * (1 - (2 * self.fraction - 1) ** 2)
        painter.translate(center)
        painter.scale(scale, scale)
        painter.translate(-center)
