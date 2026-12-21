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

from PySide6.QtCore import QEvent, QObject, QEasingCurve, QVariantAnimation, Qt
from PySide6.QtWidgets import QGraphicsEffect, QWidget

from . import platform_motion

DURATION = {"select": 140, "local": 180, "panel": 240, "view": 300,
            "body": 250, "source": 280, "progress": 250, "popover": 200, "popover-close": 150,
            "save": 400, "studio-action": 1000}
EASING = {"select": QEasingCurve.Type.OutCubic,
          "local": QEasingCurve.Type.OutCubic,
          "panel": QEasingCurve.Type.InOutCubic,
          "view": QEasingCurve.Type.OutCubic,
          "body": QEasingCurve.Type.OutCubic,
          "source": QEasingCurve.Type.InOutCubic,
          "progress": QEasingCurve.Type.OutCubic,
          "popover": QEasingCurve.Type.OutCubic,
          "popover-close": QEasingCurve.Type.OutCubic,
          "save": QEasingCurve.Type.OutCubic,
          "studio-action": QEasingCurve.Type.Linear}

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


class Motion(QObject):
    """Transitions owned by a widget, with one animation per local key.

    Replacing an animation stops it at its current value. Rapid repeated input
    snaps to the latest destination rather than queuing work. Completion belongs
    to the latest request only; cancelled requests cannot restore stale layouts.
    """

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._active: dict[str, QVariantAnimation] = {}
        self._meta: dict[str, tuple] = {}
        self._last: dict[str, float] = {}
        # A widget cannot animate while hidden/closed.  Watch the owning
        # widget so hiding/closing a window cannot leave per-frame timers
        # ticking in the background (OC-318 CI/offscreen investigation).
        self._widget = parent if isinstance(parent, QWidget) else None
        if self._widget is not None:
            self._widget.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt naming
        if watched is self._widget:
            if event.type() in (QEvent.Type.Hide, QEvent.Type.Close):
                self.stop_all(finalize=True)
            elif event.type() == QEvent.Type.Destroy:
                self.stop_all(finalize=False)
        return super().eventFilter(watched, event)

    def stop(self, key: str) -> None:
        self._meta.pop(key, None)
        animation = self._active.pop(key, None)
        if animation is not None:
            animation.stop()
            animation.deleteLater()

    def stop_all(self, *, finalize: bool = False) -> None:
        """Stop every owned animation; optionally jump to the final state."""
        for key in list(self._active):
            animation = self._active.pop(key, None)
            meta = self._meta.pop(key, None)
            if animation is None:
                continue
            animation.stop()
            animation.deleteLater()
            if not finalize or meta is None:
                continue
            setter, end, finished = meta
            try:
                setter(end)
            except RuntimeError:
                continue
            if finished is not None:
                try:
                    finished()
                except RuntimeError:
                    pass

    def running(self, key: str) -> bool:
        return key in self._active

    def animate(self, key: str, start: float, end: float, setter, *,
                kind: str = "panel", finished=None) -> None:
        self.stop(key)
        now = time.monotonic()
        rapid = (now - self._last.get(key, float("-inf"))) * 1000 < DURATION[kind]
        self._last[key] = now
        if start == end or rapid or reduced():
            self._meta.pop(key, None)
            setter(end)
            if finished is not None:
                finished()
            return
        animation = QVariantAnimation(self)
        animation.setDuration(DURATION[kind])
        animation.setEasingCurve(EASING[kind])
        animation.setStartValue(float(start))
        animation.setEndValue(float(end))
        animation.valueChanged.connect(setter)

        def complete() -> None:
            self._active.pop(key, None)
            self._meta.pop(key, None)
            animation.deleteLater()
            if finished is not None:
                finished()

        animation.finished.connect(complete)
        self._active[key] = animation
        self._meta[key] = (setter, float(end), finished)
        setter(start)
        animation.start()

    def reveal(self, key: str, widget, *, kind: str = "view") -> None:
        """Reveal a view at its final layout; do not move its input geometry."""
        effect = widget.graphicsEffect()
        if not isinstance(effect, RevealEffect):
            effect = RevealEffect(widget)
            widget.setGraphicsEffect(effect)
        effect.setEnabled(True)
        self.animate(key, 0.0, 1.0, effect.set_fraction, kind=kind,
                     finished=lambda: _remove_effect(widget, effect))

    def nod(self, key: str, widget) -> None:
        effect = widget.graphicsEffect()
        if not isinstance(effect, NodEffect):
            effect = NodEffect(widget)
            widget.setGraphicsEffect(effect)
        effect.setEnabled(True)
        self.animate(key, 0.0, 1.0, effect.set_fraction, kind="popover",
                     finished=lambda: _remove_effect(widget, effect))


def _remove_effect(widget, effect) -> None:
    """A finished transition leaves nothing behind: a disabled effect that stays
    installed still routes the widget's painting through the effect machinery,
    and nests with the cards' own drop shadows."""
    if widget.graphicsEffect() is effect:
        widget.setGraphicsEffect(None)  # Qt deletes the effect


class RevealEffect(QGraphicsEffect):
    """One clipped 8 px entrance, with no per-frame text re-layout."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.fraction = 1.0

    def set_fraction(self, value: float) -> None:
        self.fraction = value
        self.update()

    def draw(self, painter) -> None:
        painter.save()
        painter.setOpacity(self.fraction)
        rtl = self.parent().layoutDirection() == Qt.LayoutDirection.RightToLeft
        painter.translate((-1 if rtl else 1) * 8 * (1 - self.fraction), 0)
        self.drawSource(painter)
        painter.restore()


class NodEffect(RevealEffect):
    def draw(self, painter) -> None:
        painter.save()
        center = self.parent().rect().center()
        scale = 1 - .06 * (1 - (2 * self.fraction - 1) ** 2)
        painter.translate(center)
        painter.scale(scale, scale)
        painter.translate(-center)
        self.drawSource(painter)
        painter.restore()
