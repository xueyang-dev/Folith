"""Rolling counter — odometer-style numeric stepper for the Qt client.

Adapted from Bencho's "Rolling counter" (https://bencho.dev/blocks/rolling-counter)
to PySide6 / QPainter and Folith's design tokens. Copyright (c) 2026 Lorenzo Cabra,
MIT licence; full text in ``folith/resources/THIRD_PARTY_NOTICES.txt``.

Design-token mapping (Bencho CSS custom properties -> Folith semantic tokens)
-----------------------------------------------------------------------------
* ``--card`` / ``--fill-slab`` -> ``bg-surface`` (``bg-surface-sunken`` when disabled)
* ``--fill-on`` / ``--ink``    -> ``text-primary`` (``disabled-ink`` at limit / disabled)
* ``--pane-edge``              -> ``border-subtle`` (hover: ``border-strong``)
* ``--signal``                 -> ``accent`` (plus ``focus-ring`` halo on keyboard focus)
* ``--font-ui``                -> inherited app UI font stack (:data:`theme.FONT_STACK`)
                                  with OpenType tabular numerals (``tnum``)
* Button fill mix              -> sRGB ``color_mix(ink, slab, 0.06 / 0.10 / 0.13)``
                                  computed locally per paint so nothing leaks globally.

No new global colour tokens or QSS selectors are introduced: every colour is
read dynamically from :func:`folith.qt.theme.tokens` in ``paintEvent``, so
Light / Dark and Accent switching take effect immediately without rebuilding
the widget.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QImage, QKeyEvent, QLinearGradient, QMouseEvent,
    QPainter, QPainterPath, QPen, QWheelEvent,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import icons
from . import motion as motion_module
from . import style as style_module
from . import theme as theme_module

# ══ Rolling counter ══════════════════════════════════════
# A number between a minus and a plus. Every digit is a strip
# of 0–9 behind a window, and changing the number rolls the
# strips to their new digits like an odometer.
#
# ── EACH COLUMN COUNTS, IT DOES NOT SHOW ───────────────
# A column's target is not its digit but the number of whole
# tens, hundreds… in the value: 1284 is 1284 for the ones
# column, 128 for the tens, 12 for the hundreds. So 9 → 10 is
# the ones column moving FORWARD one more step (9 → 0) and the
# tens moving forward one — never a strip running back down
# through eight digits to reach zero. The strip is 0–9 and a
# second 0, and where it sits is the count taken round ten.
#
# ── ONE SPRING PER COLUMN, AND THEY GO IN TURN ─────────
# A change reaches the ones first and each column to the left
# a little later — Stagger — so a carry reads as a carry,
# rippling up the number, rather than the whole row jumping.
#
# ── THREE WAYS TO CHANGE IT ────────────────────────────
# Press a button for one step; hold it and it repeats, faster
# and in bigger steps the longer you hold. Or take the number
# itself and drag it up or down, a step every few pixels; let
# go while it is moving and it keeps rolling and runs down.

# ── one spring, for everything that settles ───────────────
# Frames, not milliseconds. `dt` is expressed in sixtieths of
# a second and the damping is RAISED to it rather than
# multiplied by it, so a dropped frame decays the same amount
# of energy as the two frames it replaced. Multiplying is the
# version that makes a spring behave differently on a busy
# page, which is the hardest kind of bug to see.
#
# The loop parks itself the moment the value has settled.
#
# 0..100 into the two numbers a spring actually has.
#
# The pair is chosen by DAMPING RATIO and then written back
# as stiffness and decay, because the ratio is the thing a
# person is actually setting and the two numbers on their own
# do not say what they add up to.
#
#   zeta = -ln(d) / (2 * sqrt(k))
#
# The first version of this ran 0.06..0.26 stiffness against
# 0.93..0.74 decay, which reads as a sensible spread and is
# not one: it puts zeta between 0.15 and 0.16 across the
# WHOLE range, so every setting overshot by about sixty per
# cent and the knob only changed how fast it did it.
#
#   0   → zeta ~0.85, heavy, arrives without a ring
#   50  → zeta ~0.41, lively and composed
#   100 → zeta ~0.20, lively, two visible rebounds
#
# Both ends shippable, which is the constraint that fixed the
# numbers rather than taste.

_FRAME_S = 1.0 / 60.0
_FRAME_MS = 16.67
_TICK_MS = 16

# Size presets aligned with Folith's design scale (FONT_STEPS & CONTROL).
# * "md": desktop form control (total height = 34px = CONTROL["lg"], font = 14px,
#   outer radius = 10px = RADIUS["md"], inner key radius = 7px concentric).
# * "lg": Bencho reference proportions (CELL = 46px, PAD = 5px, H = 56px,
#   BTN = 40px, corner = 16px, inner = 11px, font = 28px = FONT_SIZES["metric"]).
_PRESETS: dict[str, dict[str, int]] = {
    "md": {
        "cell": 28,
        "pad": 3,
        "btn_w": 28,
        "num_pad_x": 10,
        "font_size": theme_module.FONT_SIZES["reading"],  # 14px (on FONT_STEPS)
        "icon_px": 13,
        "corner": theme_module.RADIUS["md"],              # 10px
        "px": 10,                                         # a step of drag, px
    },
    "lg": {
        "cell": 46,
        "pad": 5,
        "btn_w": 40,
        "num_pad_x": 14,
        "font_size": theme_module.FONT_SIZES["metric"],   # 28px (on FONT_STEPS)
        "icon_px": 16,
        "corner": 16,
        "px": 12,                                         # a step of drag, px
    },
}


def spring_of(tune: float) -> tuple[float, float]:
    """Map bounce tuning ``0..100`` to ``(stiffness k, per-frame decay d)``."""
    clamped = _clamp(float(tune), 0.0, 100.0)
    # stiffness: how hard it is pulled toward the target
    k = 0.08 + (clamped / 100.0) * 0.16
    # decay, per frame: how much of the velocity survives
    d = 0.62 + (clamped / 100.0) * 0.2
    return k, d


def _clamp(value: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, value))


def _color_mix(fg: QColor, bg: QColor, ratio: float) -> QColor:
    """Equivalent to CSS ``color-mix(in srgb, fg (ratio*100)%, bg)``."""
    t = _clamp(ratio, 0.0, 1.0)
    # Premultiply alpha against bg if fg is translucent (e.g. dark text-primary).
    effective_t = t * fg.alphaF()
    r = round(bg.red() * (1.0 - effective_t) + fg.red() * effective_t)
    g = round(bg.green() * (1.0 - effective_t) + fg.green() * effective_t)
    b = round(bg.blue() * (1.0 - effective_t) + fg.blue() * effective_t)
    return QColor(r, g, b, 255)


def _places_for_bounds(minimum: int, maximum: int) -> int:
    peak = max(abs(int(minimum)), abs(int(maximum)), 1)
    return max(1, len(str(peak)))


@dataclass
class _Col:
    pos: float
    vel: float = 0.0
    target: float = 0.0
    due: list[float] = field(default_factory=list)
    next_targets: list[float] = field(default_factory=list)
    # Dynamic column visibility (0..1): a column arriving or leaving animates
    # its own width and opacity so the pill hugs its visible digits.
    vis: float = 0.0
    vis_vel: float = 0.0
    vis_target: float = 0.0


@dataclass
class _DragState:
    y: float
    acc: float
    v: float
    t: float


class RollingCounter(QWidget):
    """Odometer-style numeric counter with spring-rolled digit columns.

    Supports three input modes (matching Bencho's Rolling counter):
    1. Click or press-and-hold the minus / plus keys (accelerating repeats).
    2. Vertically drag the digit window up/down with release fling inertia.
    3. Keyboard (Up/Down, PageUp/PageDown, Home/End, +/-) and mouse wheel.
    """

    valueChanged = Signal(int)

    def __init__(
        self,
        value: int = 0,
        *,
        minimum: int = 0,
        maximum: int = 99999,
        step: int = 1,
        places: int | None = None,
        size: str = "md",
        bounce: float = 45.0,
        stagger: float = 45.0,
        blur: float = 50.0,
        corner: int | None = None,
        stroke: bool = True,
        show_separator: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        preset = _PRESETS.get(size, _PRESETS["md"])
        self._cell = int(preset["cell"])
        self._pad = int(preset["pad"])
        self._btn_w = int(preset["btn_w"])
        self._num_pad_x = int(preset["num_pad_x"])
        self._font_size = int(preset["font_size"])
        self._icon_px = int(preset["icon_px"])
        self._px = int(preset["px"])
        self._height = self._cell + self._pad * 2
        self._corner = int(preset["corner"] if corner is None else corner)

        self._minimum = int(minimum)
        self._maximum = max(self._minimum, int(maximum))
        self._step = max(1, int(step))
        self._places = int(places) if places is not None else _places_for_bounds(self._minimum, self._maximum)
        self._places = max(1, self._places)

        # how lively a digit lands, 0..100
        self._bounce = float(_clamp(bounce, 0.0, 100.0))
        # ms between one column moving and the next, 0..120
        self._stagger = float(_clamp(stagger, 0.0, 120.0))
        # how much a spinning digit smears, 0..100
        self._blur = float(_clamp(blur, 0.0, 100.0))
        self._stroke = bool(stroke)
        self._show_separator = bool(show_separator)

        self._value = int(_clamp(int(value), self._minimum, self._maximum))
        self._cols: list[_Col] = []
        self._sep_vis: dict[int, list[float]] = {}  # p -> [vis, vel, target]
        self._sign_vis = [0.0, 0.0, 0.0]            # [vis, vel, target] for negative values
        self._rebuild_columns(self._value)

        # Tactile button scale (1.0 at rest, 0.9 while pressed).
        self._minus_scale = 1.0
        self._plus_scale = 1.0
        self._hover_part: str | None = None
        self._pressed_part: str | None = None
        self._focus_visible = False

        # Hold-to-repeat timer (minus / plus buttons).
        self._hold_dir = 0
        self._hold_since = 0.0
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._on_hold_repeat)

        # Drag-to-scrub & fling inertia state.
        self._drag: _DragState | None = None
        self._fling_v = 0.0
        self._fling_acc = 0.0
        self._fling_timer = QTimer(self)
        self._fling_timer.setInterval(_TICK_MS)
        self._fling_timer.timeout.connect(self._on_fling_tick)

        # Spring & visibility animation loop (parks itself once settled).
        self._prev_tick = 0.0
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(_TICK_MS)
        self._tick_timer.timeout.connect(self._on_spring_tick)

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self._height)
        self._sync_accessible()

    # ── public API ─────────────────────────────────────────
    def value(self) -> int:
        return self._value

    def setValue(self, value: int, *, animate: bool = True) -> None:  # noqa: N802 - Qt naming
        clamped = int(_clamp(int(value), self._minimum, self._maximum))
        if clamped == self._value:
            return
        self._apply_value(clamped, emit=True, animate=animate)

    set_value = setValue

    def minimum(self) -> int:
        return self._minimum

    def maximum(self) -> int:
        return self._maximum

    def setRange(self, minimum: int, maximum: int) -> None:  # noqa: N802 - Qt naming
        self._minimum = int(minimum)
        self._maximum = max(self._minimum, int(maximum))
        needed = _places_for_bounds(self._minimum, self._maximum)
        if needed != self._places:
            self._places = needed
            clamped = int(_clamp(self._value, self._minimum, self._maximum))
            changed = clamped != self._value
            self._value = clamped
            self._rebuild_columns(self._value)
            self._sync_accessible()
            self.updateGeometry()
            self.update()
            if changed:
                self.valueChanged.emit(self._value)
            return
        if self._value < self._minimum or self._value > self._maximum:
            self.setValue(self._value, animate=False)
        else:
            self.update()

    def step(self) -> int:
        return self._step

    def setStep(self, step: int) -> None:  # noqa: N802 - Qt naming
        self._step = max(1, int(step))

    def setBounce(self, bounce: float) -> None:  # noqa: N802 - Qt naming
        self._bounce = float(_clamp(bounce, 0.0, 100.0))

    def setStagger(self, stagger: float) -> None:  # noqa: N802 - Qt naming
        self._stagger = float(_clamp(stagger, 0.0, 120.0))

    def setBlur(self, blur: float) -> None:  # noqa: N802 - Qt naming
        self._blur = float(_clamp(blur, 0.0, 100.0))
        self.update()

    def setCorner(self, corner: int) -> None:  # noqa: N802 - Qt naming
        self._corner = max(0, int(corner))
        self.update()

    def bump(self, delta: int) -> None:
        """The one way interactive input changes the number."""
        target = int(_clamp(self._value + int(delta), self._minimum, self._maximum))
        if target == self._value:
            return
        self._apply_value(target, emit=True, animate=True)

    def is_animating(self) -> bool:
        return self._tick_timer.isActive() or self._fling_timer.isActive()

    # ── column state & layout metrics ──────────────────────
    def _rebuild_columns(self, value: int) -> None:
        magnitude = abs(value)
        shown = max(1, len(str(magnitude)))
        self._cols = []
        self._sep_vis = {}
        for p in range(self._places):
            n = float(magnitude // (10 ** p))
            on = 1.0 if p < shown else 0.0
            self._cols.append(_Col(pos=n, vel=0.0, target=n, vis=on, vis_vel=0.0, vis_target=on))
            if p >= 3 and p % 3 == 0:
                sep_on = 1.0 if (self._show_separator and shown > p) else 0.0
                self._sep_vis[p] = [sep_on, 0.0, sep_on]
        sign_on = 1.0 if value < 0 else 0.0
        self._sign_vis = [sign_on, 0.0, sign_on]

    def _digit_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(self._font_size)
        font.setWeight(QFont.Weight.Medium)
        if self._font_size >= 24:
            font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 98.0)
        if hasattr(font, "setFeature") and hasattr(QFont, "Tag"):
            try:
                font.setFeature(QFont.Tag(b"tnum"), 1)
            except (TypeError, ValueError):
                pass
        return font

    def _column_advance(self) -> float:
        fm = QFontMetricsF(self._digit_font())
        max_digit = max(fm.horizontalAdvance(str(d)) for d in range(10))
        return max(self._font_size * 0.64, max_digit + 1.0)

    def _sep_advance(self) -> float:
        fm = QFontMetricsF(self._digit_font())
        return max(self._font_size * 0.26, fm.horizontalAdvance(",") + 0.5)

    def _sign_advance(self) -> float:
        fm = QFontMetricsF(self._digit_font())
        return max(self._font_size * 0.48, fm.horizontalAdvance("−") + 1.0)

    def _digits_content_width(self) -> float:
        col_w = self._column_advance()
        sep_w = self._sep_advance()
        width = 0.0
        if self._sign_vis[0] > 0.001:
            width += self._sign_advance() * self._sign_vis[0]
        for p in range(self._places - 1, -1, -1):
            vis = self._cols[p].vis
            if vis > 0.001:
                width += col_w * vis
            if p in self._sep_vis and self._sep_vis[p][0] > 0.001:
                width += sep_w * self._sep_vis[p][0]
        return max(col_w, width)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        # 5px (or PAD) round each key — above, below and at the box's end —
        # and the number hugs its visible digits between the two keys.
        num_w = math.ceil(self._digits_content_width()) + self._num_pad_x * 2
        total_w = self._pad * 2 + self._btn_w * 2 + num_w
        return QSize(total_w, self._height)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return self.sizeHint()

    def minus_rect(self) -> QRectF:
        return QRectF(self._pad, self._pad, self._btn_w, self._cell)

    def plus_rect(self) -> QRectF:
        return QRectF(self.width() - self._pad - self._btn_w, self._pad, self._btn_w, self._cell)

    def number_rect(self) -> QRectF:
        left = self._pad + self._btn_w
        right = self.width() - self._pad - self._btn_w
        return QRectF(left, self._pad, max(0.0, right - left), self._cell)

    def _hit_test(self, pos: QPointF) -> str | None:
        if self.minus_rect().contains(pos):
            return "minus"
        if self.plus_rect().contains(pos):
            return "plus"
        if self.number_rect().contains(pos):
            return "num"
        return None

    # ── value updates & spring loop ────────────────────────
    def _apply_value(self, new_value: int, *, emit: bool, animate: bool) -> None:
        self._value = new_value
        magnitude = abs(new_value)
        shown = max(1, len(str(magnitude)))
        still = motion_module.reduced() or not animate
        now = time.monotonic()

        for p, col in enumerate(self._cols):
            to = float(magnitude // (10 ** p))
            vis_to = 1.0 if p < shown else 0.0
            if still:
                col.pos = col.target = to
                col.vel = 0.0
                col.due.clear()
                col.next_targets.clear()
                col.vis = col.vis_target = vis_to
                col.vis_vel = 0.0
            else:
                col.due.append(now + (p * self._stagger) / 1000.0)
                col.next_targets.append(to)
                col.vis_target = vis_to

        for p, sep in self._sep_vis.items():
            sep_to = 1.0 if (self._show_separator and shown > p) else 0.0
            if still:
                sep[0] = sep[2] = sep_to
                sep[1] = 0.0
            else:
                sep[2] = sep_to

        sign_to = 1.0 if new_value < 0 else 0.0
        if still:
            self._sign_vis = [sign_to, 0.0, sign_to]
        else:
            self._sign_vis[2] = sign_to

        self._sync_accessible()
        if still:
            self._stop_spring_if_idle()
            self.updateGeometry()
            self.update()
        else:
            self._ensure_spring_running()

        if emit:
            self.valueChanged.emit(self._value)

    def _ensure_spring_running(self) -> None:
        if not self._tick_timer.isActive():
            self._prev_tick = 0.0
            self._tick_timer.start()

    def _stop_spring_if_idle(self) -> None:
        if self._tick_timer.isActive():
            self._tick_timer.stop()
            self._prev_tick = 0.0

    def _on_spring_tick(self) -> None:
        now = time.monotonic()
        dt = _clamp((now - self._prev_tick) / _FRAME_S, 0.0, 2.5) if self._prev_tick else 1.0
        self._prev_tick = now

        k, d = spring_of(self._bounce)
        busy = False
        width_changed = False

        for col in self._cols:
            # targets that have waited their turn
            while col.due and col.due[0] <= now:
                col.due.pop(0)
                col.target = col.next_targets.pop(0)
            if col.due:
                busy = True

            # a column far from home jumps most of the way in whole
            # turns first — it looks the same, and a flick does not
            # leave the ones column spinning for a second
            gap = col.target - col.pos
            if abs(gap) > 24.0:
                sign = 1.0 if gap > 0.0 else -1.0
                col.pos += round((gap - sign * 24.0) / 10.0) * 10.0

            col.vel += (col.target - col.pos) * k * dt
            col.vel *= d ** dt
            col.pos += col.vel * dt
            if abs(col.target - col.pos) < 0.004 and abs(col.vel) < 0.004:
                col.pos = col.target
                col.vel = 0.0
            else:
                busy = True

            # Column width / opacity spring (matches CSS 320ms overshoot feel).
            if abs(col.vis_target - col.vis) >= 0.003 or abs(col.vis_vel) >= 0.003:
                before = col.vis
                col.vis_vel += (col.vis_target - col.vis) * 0.16 * dt
                col.vis_vel *= 0.72 ** dt
                col.vis = _clamp(col.vis + col.vis_vel * dt, 0.0, 1.05)
                if abs(col.vis_target - col.vis) < 0.003 and abs(col.vis_vel) < 0.003:
                    col.vis = col.vis_target
                    col.vis_vel = 0.0
                else:
                    busy = True
                if abs(col.vis - before) > 0.001:
                    width_changed = True

        for sep in self._sep_vis.values():
            if abs(sep[2] - sep[0]) >= 0.003 or abs(sep[1]) >= 0.003:
                before = sep[0]
                sep[1] += (sep[2] - sep[0]) * 0.16 * dt
                sep[1] *= 0.72 ** dt
                sep[0] = _clamp(sep[0] + sep[1] * dt, 0.0, 1.05)
                if abs(sep[2] - sep[0]) < 0.003 and abs(sep[1]) < 0.003:
                    sep[0] = sep[2]
                    sep[1] = 0.0
                else:
                    busy = True
                if abs(sep[0] - before) > 0.001:
                    width_changed = True

        if abs(self._sign_vis[2] - self._sign_vis[0]) >= 0.003 or abs(self._sign_vis[1]) >= 0.003:
            before = self._sign_vis[0]
            self._sign_vis[1] += (self._sign_vis[2] - self._sign_vis[0]) * 0.16 * dt
            self._sign_vis[1] *= 0.72 ** dt
            self._sign_vis[0] = _clamp(self._sign_vis[0] + self._sign_vis[1] * dt, 0.0, 1.05)
            if abs(self._sign_vis[2] - self._sign_vis[0]) < 0.003 and abs(self._sign_vis[1]) < 0.003:
                self._sign_vis[0] = self._sign_vis[2]
                self._sign_vis[1] = 0.0
            else:
                busy = True
            if abs(self._sign_vis[0] - before) > 0.001:
                width_changed = True

        # Tactile key scale settle (0.9 while pressed, 1.0 released).
        target_minus = 0.9 if self._pressed_part == "minus" else 1.0
        target_plus = 0.9 if self._pressed_part == "plus" else 1.0
        for attr, target in (("_minus_scale", target_minus), ("_plus_scale", target_plus)):
            cur = getattr(self, attr)
            if abs(target - cur) > 0.002:
                rate = 0.35 if target < cur else 0.24
                cur += (target - cur) * min(1.0, rate * dt)
                if abs(target - cur) <= 0.002:
                    cur = target
                else:
                    busy = True
                setattr(self, attr, cur)

        if width_changed:
            self.updateGeometry()
        self.update()
        if not busy:
            self._stop_spring_if_idle()

    # ── holding a button ───────────────────────────────────
    def _start_hold(self, direction: int) -> None:
        self._release_hold()
        self._hold_dir = direction
        self._hold_since = time.monotonic()
        self.bump(direction * self._step)
        self._hold_timer.start(380)

    def _on_hold_repeat(self) -> None:
        if not self._hold_dir or not self.isEnabled():
            self._release_hold()
            return
        held_ms = (time.monotonic() - self._hold_since) * 1000.0
        # ones, then tens after a second and a half
        mult = 10 if held_ms > 1500.0 else 1
        self.bump(self._hold_dir * self._step * mult)
        interval = 55 if held_ms > 900.0 else 90
        self._hold_timer.start(interval)

    def _release_hold(self) -> None:
        self._hold_timer.stop()
        self._hold_dir = 0

    # ── taking the number itself (drag + fling) ────────────
    def _steps_from_acc(self, acc: float) -> float:
        n = math.floor(acc / self._px) if acc > 0 else math.ceil(acc / self._px)
        if n:
            self.bump(int(n) * self._step)
        return acc - n * self._px

    def _stop_fling(self) -> None:
        self._fling_timer.stop()
        self._fling_v = 0.0
        self._fling_acc = 0.0

    def _on_fling_tick(self) -> None:
        if not self.isEnabled():
            self._stop_fling()
            return
        self._fling_acc = self._steps_from_acc(self._fling_acc + self._fling_v)
        self._fling_v *= 0.94
        at_edge = ((self._fling_v < 0 and self._value <= self._minimum)
                   or (self._fling_v > 0 and self._value >= self._maximum))
        if abs(self._fling_v) <= 0.4 or at_edge:
            self._stop_fling()

    # ── Qt events ──────────────────────────────────────────
    def _update_cursor(self, part: str | None) -> None:
        if not self.isEnabled():
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if part == "minus":
            self.setCursor(Qt.CursorShape.PointingHandCursor
                           if self._value > self._minimum else Qt.CursorShape.ArrowCursor)
        elif part == "plus":
            self.setCursor(Qt.CursorShape.PointingHandCursor
                           if self._value < self._maximum else Qt.CursorShape.ArrowCursor)
        elif part == "num":
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt naming
        if not self.isEnabled() or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        pos = event.position()
        part = self._hit_test(pos)
        if part == "minus" and self._value > self._minimum:
            self._stop_fling()
            self._pressed_part = "minus"
            if motion_module.reduced():
                self._minus_scale = 0.9
            else:
                self._ensure_spring_running()
            self._start_hold(-1)
            self.update()
            event.accept()
            return
        if part == "plus" and self._value < self._maximum:
            self._stop_fling()
            self._pressed_part = "plus"
            if motion_module.reduced():
                self._plus_scale = 0.9
            else:
                self._ensure_spring_running()
            self._start_hold(1)
            self.update()
            event.accept()
            return
        if part == "num":
            self._stop_fling()
            self._drag = _DragState(y=pos.y(), acc=0.0, v=0.0, t=time.monotonic())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt naming
        pos = event.position()
        if self._drag is not None:
            now = time.monotonic()
            # up is more
            dy = self._drag.y - pos.y()
            self._drag.y = pos.y()
            dt_ms = max(1.0, (now - self._drag.t) * 1000.0)
            self._drag.t = now
            self._drag.v = self._drag.v * 0.6 + (dy / dt_ms) * 0.4
            self._drag.acc = self._steps_from_acc(self._drag.acc + dy)
            event.accept()
            return
        if self._pressed_part in ("minus", "plus"):
            if self._hit_test(pos) != self._pressed_part:
                self._release_hold()
                self._pressed_part = None
                if motion_module.reduced():
                    self._minus_scale = self._plus_scale = 1.0
                else:
                    self._ensure_spring_running()
                self.update()
            event.accept()
            return
        part = self._hit_test(pos)
        if part != self._hover_part:
            self._hover_part = part
            self._update_cursor(part)
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt naming
        if event.button() == Qt.MouseButton.LeftButton:
            if self._pressed_part is not None:
                self._release_hold()
                self._pressed_part = None
                if motion_module.reduced():
                    self._minus_scale = self._plus_scale = 1.0
                else:
                    self._ensure_spring_running()
                self._update_cursor(self._hit_test(event.position()))
                self.update()
                event.accept()
                return
            if self._drag is not None:
                g = self._drag
                self._drag = None
                if not motion_module.reduced():
                    # a hand that stopped before letting go threw nothing
                    idle_ms = (time.monotonic() - g.t) * 1000.0
                    v = 0.0 if idle_ms > 90.0 else g.v * _FRAME_MS
                    if abs(v) >= 2.0:
                        self._fling_v = v
                        self._fling_acc = g.acc
                        self._fling_timer.start()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._release_hold()
        if self._pressed_part is not None:
            self._pressed_part = None
            if motion_module.reduced():
                self._minus_scale = self._plus_scale = 1.0
            else:
                self._ensure_spring_running()
        if self._hover_part is not None:
            self._hover_part = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt naming
        if not self.isEnabled():
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if delta == 0:
            delta = event.pixelDelta().y()
        if delta != 0:
            self._stop_fling()
            self.bump(self._step if delta > 0 else -self._step)
            event.accept()
            return
        super().wheelEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt naming
        # Match CSS :focus-visible — show the accent focus ring for keyboard
        # navigation without leaving a permanent ring after a mouse click.
        self._focus_visible = event.reason() not in (
            Qt.FocusReason.MouseFocusReason,
            Qt.FocusReason.ActiveWindowFocusReason,
        )
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._focus_visible = False
        self.update()
        super().focusOutEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt naming
        if not self.isEnabled():
            super().keyPressEvent(event)
            return
        if not self._focus_visible:
            self._focus_visible = True
            self.update()
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Right, Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._stop_fling()
            self.bump(self._step)
            event.accept()
            return
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Minus):
            self._stop_fling()
            self.bump(-self._step)
            event.accept()
            return
        if key == Qt.Key.Key_PageUp:
            self._stop_fling()
            self.bump(self._step * 10)
            event.accept()
            return
        if key == Qt.Key.Key_PageDown:
            self._stop_fling()
            self.bump(-self._step * 10)
            event.accept()
            return
        if key == Qt.Key.Key_Home:
            self._stop_fling()
            self.setValue(self._minimum)
            event.accept()
            return
        if key == Qt.Key.Key_End:
            self._stop_fling()
            self.setValue(self._maximum)
            event.accept()
            return
        super().keyPressEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if not self.isEnabled():
            self._release_hold()
            self._stop_fling()
            self._drag = None
            self._pressed_part = None
            self._minus_scale = self._plus_scale = 1.0

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._release_hold()
        self._stop_fling()
        self._stop_spring_if_idle()
        super().hideEvent(event)

    def _sync_accessible(self) -> None:
        self.setAccessibleDescription(str(self._value))

    # ── painting ───────────────────────────────────────────
    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        tokens = theme_module.tokens(style_module.current_theme())
        enabled = self.isEnabled()

        slab = theme_module.qcolor(tokens["bg-surface"] if enabled else tokens["bg-surface-sunken"])
        ink = theme_module.qcolor(tokens["text-primary"] if enabled else tokens["disabled-ink"])
        disabled_ink = theme_module.qcolor(tokens["disabled-ink"])
        edge_token = "border-strong" if (self._hover_part is not None and enabled) else "border-subtle"
        edge = theme_module.qcolor(tokens[edge_token])
        signal = theme_module.qcolor(tokens["accent"])

        rect = QRectF(self.rect())
        slab_rect = rect.adjusted(0.5, 0.5, -0.5, -0.5)
        r = _clamp(float(self._corner), 0.0, self._height / 2.0)
        # the keys sit concentric in the box at any corner radius
        inner = max(0.0, r - self._pad)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # 1. Slab background + outer edge stroke / keyboard focus ring.
        painter.setBrush(slab)
        if self.hasFocus() and self._focus_visible and enabled:
            painter.setPen(QPen(signal, 1.5))
            painter.drawRoundedRect(slab_rect.adjusted(0.5, 0.5, -0.5, -0.5), r, r)
            halo = theme_module.qcolor(tokens["focus-ring"])
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(halo, 2.0))
            painter.drawRoundedRect(slab_rect.adjusted(2.0, 2.0, -2.0, -2.0),
                                    max(0.0, r - 1.5), max(0.0, r - 1.5))
        elif self._stroke:
            painter.setPen(QPen(edge, 1.0))
            painter.drawRoundedRect(slab_rect, r, r)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(slab_rect, r, r)

        # 2. Minus & Plus keys.
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        self._paint_key(
            painter,
            self.minus_rect(),
            icon_name="minus",
            radius=inner,
            slab=slab,
            ink=ink,
            disabled_ink=disabled_ink,
            can_step=enabled and self._value > self._minimum,
            hovered=self._hover_part == "minus",
            pressed=self._pressed_part == "minus",
            scale=self._minus_scale,
            dpr=dpr,
        )
        self._paint_key(
            painter,
            self.plus_rect(),
            icon_name="plus",
            radius=inner,
            slab=slab,
            ink=ink,
            disabled_ink=disabled_ink,
            can_step=enabled and self._value < self._maximum,
            hovered=self._hover_part == "plus",
            pressed=self._pressed_part == "plus",
            scale=self._plus_scale,
            dpr=dpr,
        )

        # 3. Rolling digit window (masked with 20% top/bottom fade).
        self._paint_digits(painter, self.number_rect(), ink=ink, dpr=dpr)
        painter.end()

    def _paint_key(
        self,
        painter: QPainter,
        rect: QRectF,
        *,
        icon_name: str,
        radius: float,
        slab: QColor,
        ink: QColor,
        disabled_ink: QColor,
        can_step: bool,
        hovered: bool,
        pressed: bool,
        scale: float,
        dpr: float,
    ) -> None:
        if not can_step:
            fill = _color_mix(ink, slab, 0.03)
            icon_color = disabled_ink
        elif pressed:
            fill = _color_mix(ink, slab, 0.13)
            icon_color = ink
        elif hovered:
            fill = _color_mix(ink, slab, 0.10)
            icon_color = ink
        else:
            fill = _color_mix(ink, slab, 0.06)
            icon_color = ink

        painter.save()
        if abs(scale - 1.0) > 0.001:
            center = rect.center()
            painter.translate(center)
            painter.scale(scale, scale)
            painter.translate(-center)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)

        px = max(1, round(self._icon_px * dpr))
        pixmap = icons.render(icon_name, px, px, icon_color, stroke=2.2, dpr=dpr)
        ix = rect.center().x() - self._icon_px / 2.0
        iy = rect.center().y() - self._icon_px / 2.0
        painter.drawPixmap(QPointF(ix, iy), pixmap)
        painter.restore()

    def _paint_digits(
        self,
        painter: QPainter,
        rect: QRectF,
        *,
        ink: QColor,
        dpr: float,
    ) -> None:
        w = int(math.ceil(rect.width()))
        h = int(math.ceil(rect.height()))
        if w <= 0 or h <= 0:
            return

        # Render onto a premultiplied ARGB32 QImage so CompositionMode_DestinationIn
        # applies Bencho's vertical edge fade mask identically on every backend.
        surface = QImage(max(1, round(w * dpr)), max(1, round(h * dpr)),
                         QImage.Format.Format_ARGB32_Premultiplied)
        surface.setDevicePixelRatio(dpr)
        surface.fill(0)

        sp = QPainter(surface)
        sp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        sp.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        font = self._digit_font()
        sp.setFont(font)

        col_w = self._column_advance()
        sep_w = self._sep_advance()
        sign_w = self._sign_advance()
        content_w = self._digits_content_width()
        x = (rect.width() - content_w) / 2.0
        cell = float(self._cell)

        # Optional leading minus sign for negative ranges.
        if self._sign_vis[0] > 0.005:
            vis = _clamp(self._sign_vis[0], 0.0, 1.0)
            sw = sign_w * self._sign_vis[0]
            sp.save()
            sp.setOpacity(vis)
            sp.setPen(ink)
            sp.drawText(QRectF(x, 0.0, sw, cell), Qt.AlignmentFlag.AlignCenter, "−")
            sp.restore()
            x += sw

        for p in range(self._places - 1, -1, -1):
            col = self._cols[p]
            if col.vis > 0.005:
                cw = col_w * col.vis
                alpha = _clamp(col.vis, 0.0, 1.0)
                m = ((col.pos % 10.0) + 10.0) % 10.0
                smear = min(3.0, abs(col.vel) * 2.4) * (self._blur / 50.0)

                sp.save()
                clip = QPainterPath()
                clip.addRect(QRectF(x, 0.0, cw, cell))
                sp.setClipPath(clip)

                base_idx = math.floor(m)
                # Draw the digit currently inside the window and its immediate
                # neighbours on the 0–9–0 strip.
                for offset in (-1, 0, 1, 2):
                    idx = base_idx + offset
                    digit_y = (idx - m) * cell
                    if digit_y <= -cell or digit_y >= cell:
                        continue
                    glyph = str(idx % 10)
                    slot = QRectF(x, digit_y, cw, cell)
                    if smear > 0.15:
                        # Directional vertical motion smear along the rolling strip.
                        ghost_color = QColor(ink)
                        core_alpha = alpha * (1.0 - min(0.32, smear * 0.09))
                        for shift, weight in (
                            (-smear * 2.4, 0.13),
                            (-smear * 1.2, 0.24),
                            (smear * 1.2, 0.24),
                            (smear * 2.4, 0.13),
                        ):
                            sp.setOpacity(alpha * weight)
                            sp.setPen(ghost_color)
                            sp.drawText(slot.translated(0.0, shift),
                                        Qt.AlignmentFlag.AlignCenter, glyph)
                        sp.setOpacity(core_alpha)
                    else:
                        sp.setOpacity(alpha)
                    sp.setPen(ink)
                    sp.drawText(slot, Qt.AlignmentFlag.AlignCenter, glyph)
                sp.restore()
                x += cw

            if p in self._sep_vis and self._sep_vis[p][0] > 0.005:
                sv = self._sep_vis[p][0]
                sw = sep_w * sv
                sp.save()
                sp.setOpacity(_clamp(sv, 0.0, 1.0))
                sp.setPen(ink)
                sp.drawText(QRectF(x, 0.0, sw, cell), Qt.AlignmentFlag.AlignCenter, ",")
                sp.restore()
                x += sw

        # Rolling digits fade at the window's top and bottom 20% edges:
        # mask-image: linear-gradient(transparent, #000 20%, #000 80%, transparent)
        mask = QLinearGradient(0.0, 0.0, 0.0, cell)
        mask.setColorAt(0.0, QColor(0, 0, 0, 0))
        mask.setColorAt(0.20, QColor(0, 0, 0, 255))
        mask.setColorAt(0.80, QColor(0, 0, 0, 255))
        mask.setColorAt(1.0, QColor(0, 0, 0, 0))
        sp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        sp.fillRect(QRectF(0.0, 0.0, rect.width(), cell), mask)
        sp.end()

        painter.drawImage(rect.topLeft(), surface)
