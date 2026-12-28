"""Living Editorial Studio panoramic stage: dynamic parallel seats and delivery handoff."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from math import pi, sin

from PySide6.QtCore import QElapsedTimer, QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QRegion, QTransform
from PySide6.QtWidgets import QAbstractButton, QApplication, QSizePolicy, QWidget

from folith.desktop import paths as desktop_paths
from .. import i18n, icons, motion, style, theme
from .overview import Overview
from .portrait import (
    FPS, FRAME_COUNT, ROLES, SETTLE_FRAMES, WALK_POSES, paint_manuscript, paint_parcel, portrait,
)

#: Normalized (cx, foot_y, height_frac) anchors calibrated to chair seats behind desks.
ANCHORS = {
    "light": {
        "details": (0.138, 0.462, 0.130),
        "terms": (0.233, 0.413, 0.130),
        "terms_corner": (0.345, 0.395),
        "translate": (
            (0.197, 0.684, 0.142),
            (0.268, 0.641, 0.140),
            (0.338, 0.599, 0.138),
            (0.401, 0.561, 0.136),
        ),
        "translate_end": (0.450, 0.530),
        "review": (
            (0.548, 0.436, 0.136),
            (0.619, 0.484, 0.136),
        ),
        "review_dense": ((0.486, 0.395), (0.636, 0.498)),
        "deliver_home": (0.803, 0.592, 0.148),
        "deliver_mid": (0.613, 0.488),
        "deliver_end": (0.591, 0.896, 0.226),
        "chief_desk": (0.500, 0.935),
    },
    "dark": {
        "details": (0.114, 0.404, 0.136),
        "terms": (0.242, 0.339, 0.136),
        "terms_corner": (0.380, 0.321),
        "translate": (
            (0.203, 0.692, 0.148),
            (0.294, 0.636, 0.144),
            (0.382, 0.582, 0.140),
            (0.469, 0.528, 0.136),
        ),
        "translate_end": (0.521, 0.495),
        "review": (
            (0.669, 0.356, 0.142),
            (0.752, 0.414, 0.142),
        ),
        "review_dense": ((0.605, 0.312), (0.770, 0.427)),
        "deliver_home": (0.812, 0.670, 0.150),
        "deliver_mid": (0.632, 0.545),
        "deliver_end": (0.568, 0.876, 0.230),
        "chief_desk": (0.468, 0.930),
    },
}

#: Exact normalized tabletop & front-apron polygons copied from room_{light,dark}.jpg
#: to paint ABOVE seated mascots' lower bodies (2.5D isometric painter's algorithm).
DESK_OCCLUDERS = {
    "light": (
        ((0.107, 0.449), (0.180, 0.413), (0.210, 0.437), (0.210, 0.447), (0.137, 0.486), (0.107, 0.460)),
        ((0.207, 0.398), (0.275, 0.364), (0.303, 0.389), (0.303, 0.398), (0.236, 0.436), (0.207, 0.409)),
        ((0.171, 0.672), (0.445, 0.506), (0.495, 0.541), (0.495, 0.553), (0.223, 0.728), (0.171, 0.684)),
        ((0.468, 0.411), (0.511, 0.382), (0.635, 0.467), (0.635, 0.480), (0.591, 0.516), (0.468, 0.425)),
        ((.722, .535), (.751, .512), (.884, .606), (.881, .698), (.854, .722), (.725, .622)),
        ((0.312, 1.000), (0.348, 0.879), (0.652, 0.879), (0.688, 1.000)),
    ),
    "dark": (
        ((0.079, 0.392), (0.175, 0.344), (0.214, 0.379), (0.214, 0.391), (0.117, 0.443), (0.079, 0.405)),
        ((0.213, 0.324), (0.299, 0.281), (0.335, 0.312), (0.335, 0.324), (0.248, 0.371), (0.213, 0.336)),
        ((0.168, 0.684), (0.526, 0.463), (0.593, 0.515), (0.593, 0.530), (0.238, 0.766), (0.168, 0.700)),
        ((0.554, 0.328), (0.614, 0.289), (0.785, 0.408), (0.785, 0.425), (0.720, 0.474), (0.554, 0.345)),
        ((0.270, 1.000), (0.308, 0.858), (0.625, 0.858), (0.656, 1.000)),
    ),
}


def _ease(t: float) -> float:
    t = max(0., min(1., t))
    return t * t * (3 - 2 * t)


#: One delivery handoff performance lasts ~700 ms at ``portrait.FPS`` (30 fps).
DELIVERY_TRAVEL_FRAMES = 8
DELIVERY_PLACE_FRAMES = 6
DELIVERY_RETURN_FRAMES = 7
DELIVERY_HANDOFF_FRAMES = (
    DELIVERY_TRAVEL_FRAMES + DELIVERY_PLACE_FRAMES + DELIVERY_RETURN_FRAMES)


@dataclass
class _Trip:
    """A round trip. Only a delivery to the chief has no receiving seat."""

    target: str | None
    start: int
    travel: int
    elapsed: int = 0
    from_right: bool = False
    transfer_frames: int = FRAME_COUNT
    return_travel: int | None = None

    @property
    def _return_travel(self) -> int:
        return self.travel if self.return_travel is None else self.return_travel

    @property
    def duration(self):
        return self.travel + self.transfer_frames + self._return_travel

    @property
    def distance(self):
        if self.elapsed < self.travel:
            return _ease(self.elapsed / max(1, self.travel))
        if self.elapsed < self.travel + self.transfer_frames:
            return 1.0
        return _ease(max(0, self.duration - self.elapsed) / max(1, self._return_travel))

    @property
    def transfer(self):
        return _ease((self.elapsed - self.travel) / max(1, self.transfer_frames))

    @property
    def handoff_ms(self) -> float:
        return round(self.duration * 1000.0 / FPS, 1)

    def pose(self):
        if self.elapsed < self.travel:
            return "carry", self.elapsed % FRAME_COUNT
        if self.elapsed < self.travel + self.transfer_frames:
            return "offer", self.elapsed - self.travel
        return "return", (self.elapsed - self.travel - self.transfer_frames) % FRAME_COUNT


@dataclass
class SeatState:
    """Read-only live projection for one seated mascot in the studio."""

    seat_id: str
    role: str  # details | terms | translate | review | deliver
    title: str
    pill: str
    activity: str = "idle"  # idle | working | needs_chief
    tone: str = "idle"  # done | active | attention | error | idle
    badge: str = ""
    badge_tone: str = "attention"
    scope: str = ""
    connection: str = ""
    progress_text: str = ""
    source_heading: str = ""
    target_heading: str = ""
    sample_source: str = ""
    sample_target: str = ""
    translation: str = ""
    review_id: str = ""
    primary_cta: str = ""
    segment_index: int | None = None
    target_page: str = "translate"
    phase_offset: float = 0.0
    role_event: dict = field(default_factory=dict)
    event_basis: str = ""


@lru_cache(maxsize=6)
def _room_pixmap(mode: str, rtl: bool) -> QPixmap:
    key = "dark" if mode == "dark" else "light"
    path = desktop_paths.resource_path("folith", "resources", "studio", f"room_{key}.jpg")
    pix = QPixmap(str(path))
    if pix.isNull() or not rtl:
        return pix
    return pix.transformed(pix.trueMatrix(
        QTransform(-1, 0, 0, 1, 0, 0),
        pix.width(), pix.height(),
    ))


class SeatOverlay(QAbstractButton):
    """One native, keyboard-accessible mascot seat positioned over an office desk."""

    def __init__(self, seat_id: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.seat_id = seat_id
        self.state = SeatState(seat_id=seat_id, role="translate", title="", pill="")
        self._sprite_h = 84
        self.pose = ("rest", 0)
        self.facing_left = False
        self.cue: tuple[str, int] | None = None
        self._pill_rect = QRectF()
        self._pill_text = ""
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_SIZES["label"])
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)

    def nextCheckState(self) -> None:  # noqa: N802
        # Selection is owned by StudioStage so clicking never deselects the active inspector target.
        pass

    def apply_state(self, state: SeatState) -> None:
        if self.state == state:
            return
        self.state = state
        parts = [state.title]
        if state.progress_text:
            parts.append(state.progress_text)
        if state.scope and state.scope not in ("—",) and state.scope not in parts:
            parts.append(state.scope)
        if state.badge:
            parts.append(state.badge)
        accessible = " · ".join(parts)
        self.setText(accessible)
        self.setAccessibleName(accessible)
        detail = " · ".join(
            part for part in (state.scope, state.connection, state.sample_source,
                              state.sample_target, state.event_basis)
            if part and part != "—"
        )
        self.setAccessibleDescription(detail or accessible)
        self.setToolTip(f"{accessible}\n{state.scope}".strip())
        self.update()

    def set_sprite_height(self, height: int) -> None:
        clamped = max(44, min(230, int(height)))
        if clamped != self._sprite_h:
            self._sprite_h = clamped

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            stage = self.parentWidget()
            if hasattr(stage, "keyPressArrow") and stage.keyPressArrow(event):
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        stage = self.parentWidget()
        if stage is not None:
            stage.update()
        if hasattr(stage, "refresh_foreground"):
            stage.refresh_foreground()

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        stage = self.parentWidget()
        if stage is not None:
            stage.update()
        if hasattr(stage, "refresh_foreground"):
            stage.refresh_foreground()

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        stage = self.parentWidget()
        if stage is not None:
            stage.update()
        if hasattr(stage, "refresh_foreground"):
            stage.refresh_foreground()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        stage = self.parentWidget()
        if stage is not None:
            stage.update()
        if hasattr(stage, "refresh_foreground"):
            stage.refresh_foreground()

    def advance(self, tick: int) -> int:
        """Select a pose and return ticks to the next visible change."""
        if self.cue:
            action, start = self.cue
            elapsed = tick - start
            if action == "handoff":
                if elapsed < FRAME_COUNT:
                    self.pose = ("handoff", elapsed)
                    return 1
                elapsed -= FRAME_COUNT
            if self.state.activity == "idle" and elapsed < SETTLE_FRAMES:
                self.pose = ("doze" if action == "doze" else "settle", elapsed)
                return 1
            self.cue = None
        if self.state.activity == "working":
            offset = round(self.state.phase_offset * FRAME_COUNT)
            self.pose = ("work", (tick + offset) % FRAME_COUNT)
            return 1
        if self.state.activity == "needs_chief":
            self.pose = ("work", 0)
            return 0
        # A three-second breath, staggered between neighbours. Keep eyes closed.
        phase = tick // 3 + round(self.state.phase_offset * FRAME_COUNT)
        self.pose = ("rest", phase % FRAME_COUNT)
        return 3 - tick % 3

    def paintEvent(self, event) -> None:  # noqa: N802
        # Visuals are painted unclipped on StudioStage (sprites) and _ForegroundLayer (pills)
        # so wide props like magnifying glasses and pencils never clip at the tight click hitbox.
        pass

    def paint_sprite(self, p: QPainter, offset: QPointF) -> None:
        """Paint selection aura, optional floor shadow, and full unclipped mascot sprite."""
        mode = style.current_theme()
        tokens = theme.tokens(mode)

        def color(key: str):
            return theme.qcolor(tokens[key])

        p.save()
        p.translate(offset)
        w = self.width()
        mid = w / 2.0
        action, frame = self.pose
        dpr = self.devicePixelRatioF()
        layer = "body" if self.state.role in ("translate", "deliver") else "all"
        mirrored = self.facing_left if action in WALK_POSES else layer == "body" and self.isRightToLeft()
        pix = portrait(self.state.role, self._sprite_h, dpr, mode, frame, action, layer=layer,
                       mirrored=mirrored)
        pw = pix.deviceIndependentSize().width()
        ph = pix.deviceIndependentSize().height()

        pill_h = 22.0
        sprite_top = pill_h + 6.0
        sprite_cy = sprite_top + ph * 0.52

        selected = self.isChecked()
        hovered = self.underMouse()
        if selected or hovered:
            radius = max(pw, ph) * 0.62
            halo = QRadialGradient(mid, sprite_cy, radius)
            accent = color("accent")
            accent.setAlphaF(0.28 if selected else 0.14)
            halo.setColorAt(0.0, accent)
            accent.setAlphaF(0.0)
            halo.setColorAt(1.0, accent)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(mid, sprite_cy), radius, radius * 0.85)

        if action in ("carry", "offer", "return"):
            shadow = color("text-primary")
            shadow.setAlpha(34 if mode == "light" else 70)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(shadow)
            p.drawEllipse(QPointF(mid, sprite_top + ph - 3.0), pw * 0.34, 4.0)

        self.draw_layer(p, pix)
        p.restore()

    def draw_layer(self, p: QPainter, pix: QPixmap) -> None:
        p.save()
        p.translate(self.width() / 2, 28)
        p.drawPixmap(QPointF(-pix.deviceIndependentSize().width() / 2, 0), pix)
        p.restore()

    def paint_desk_tools(self, p: QPainter, mode: str) -> None:
        action, frame = self.pose
        if action == "rest" or action in WALK_POSES:
            return
        tools = portrait(self.state.role, self._sprite_h, self.devicePixelRatioF(), mode, frame, action,
                         layer="desk", mirrored=self.isRightToLeft())
        p.save()
        p.translate(self.x(), self.y())
        self.draw_layer(p, tools)
        p.restore()

    def compute_pill_rect(self, stage_w: int, lane_width: float | None = None) -> QRectF:
        """Compute the exact stage-local floating pill rectangle for painting & click hit-testing."""
        fm = self.fontMetrics()
        self._pill_text = self.state.pill or self.state.title
        if lane_width and fm.horizontalAdvance(self._pill_text) + 24 > lane_width:
            self._pill_text = self.state.title
            if fm.horizontalAdvance(self._pill_text) + 24 > lane_width:
                number = int(self.seat_id.split("-")[1]) + 1
                self._pill_text = (i18n.tr("译{n}", n=number) if self.state.role == "translate"
                                   else i18n.tr("审{n}", n=number))
        pill_h = 24.0
        max_pill_w = max(48.0, min(192.0, float(stage_w - 8)))
        pill_w = min(max_pill_w, float(fm.horizontalAdvance(self._pill_text) + 24))
        center_x = self.x() + self.width() / 2.0
        px = max(4.0, min(float(stage_w) - pill_w - 4.0, center_x - pill_w / 2.0))
        py = max(4.0, float(self.y()) + 1.0)
        self._pill_rect = QRectF(px, py, pill_w, pill_h)
        return self._pill_rect

    def paint_pill_and_badge(self, p: QPainter, offset: QPointF, stage_w: int) -> None:
        """Draw crisp floating status pill & badge on top of desks and sprites."""
        mode = style.current_theme()
        tokens = theme.tokens(mode)

        def color(key: str):
            return theme.qcolor(tokens[key])

        p.save()
        p.setFont(self.font())
        w = self.width()
        center_x = offset.x() + w / 2.0
        selected = self.isChecked()
        fm = self.fontMetrics()
        label_text = self._pill_text
        pill_rect = self._pill_rect
        pill_h = pill_rect.height()
        bg = color("accent-fill" if selected else "bg-surface")
        if not selected:
            bg.setAlpha(248 if self.underMouse() else 233)
        p.setBrush(bg)
        if self.hasFocus() or self.underMouse():
            border_col = color("text-primary" if selected else "accent")
            border_w = 1.8
        elif selected:
            border_col = bg
            border_w = 1.0
        elif self.state.tone in ("attention", "error"):
            border_col = color(theme.STATUS_TONES[self.state.tone])
            border_w = 1.3
        else:
            border_col = color("border-subtle")
            border_w = 1.0
        p.setPen(QPen(border_col, border_w))
        p.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)
        if selected:
            p.setPen(Qt.PenStyle.NoPen)
            pointer = QPainterPath(QPointF(center_x - 5, pill_rect.bottom() - 1))
            pointer.lineTo(center_x, pill_rect.bottom() + 4)
            pointer.lineTo(center_x + 5, pill_rect.bottom() - 1)
            p.drawPath(pointer)

        rtl = self.isRightToLeft()
        dot_x = pill_rect.right() - 9.5 if rtl else pill_rect.left() + 9.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color("text-on-accent" if selected else theme.STATUS_TONES[self.state.tone]))
        p.drawEllipse(QPointF(dot_x, pill_rect.center().y()), 3.2, 3.2)

        p.setPen(color("text-on-accent" if selected else "text-primary"))
        text_rect = pill_rect.adjusted(6.0 if rtl else 16.0, 0.0, -16.0 if rtl else -6.0, 0.0)
        elided = fm.elidedText(label_text, Qt.TextElideMode.ElideRight, max(0, int(text_rect.width())))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, elided)

        if self.state.badge:
            bf = QFont(self.font())
            bf.setPixelSize(theme.FONT_SIZES["micro"])
            bf.setWeight(QFont.Weight.Bold)
            p.setFont(bf)
            bfm = p.fontMetrics()
            bw = max(18.0, bfm.horizontalAdvance(self.state.badge) + 10.0)
            bh = 18.0
            # Reviewer labels descend towards the courier. Put the alert
            # on the opposite side so it cannot touch the next label.
            side = -1 if self.state.role == "review" else 1
            shift = side * (-1 if rtl else 1) * (self._sprite_h * 0.24 + bw / 2)
            bx = max(4.0, min(float(stage_w) - bw - 4.0, center_x + shift - bw / 2))
            by = pill_rect.bottom() + 4.0
            brect = QRectF(bx, by, bw, bh)
            b_tone = theme.STATUS_TONES.get(self.state.badge_tone, "warning")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color(b_tone))
            p.drawRoundedRect(brect, bh / 2.0, bh / 2.0)
            p.setPen(color("text-on-status"))
            p.drawText(brect, Qt.AlignmentFlag.AlignCenter, self.state.badge)
        p.restore()


class _ForegroundLayer(QWidget):
    """Click-through 2.5D foreground: wooden desk occluders + crisp floating seat pills."""

    def __init__(self, stage: StudioStage) -> None:
        super().__init__(stage)
        self.stage = stage
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def paintEvent(self, event) -> None:  # noqa: N802
        mode = style.current_theme()
        key = "dark" if mode == "dark" else "light"
        tokens = theme.tokens(mode)

        def color(token: str):
            return theme.qcolor(tokens[token])

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        frame = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        frame_clip = QPainterPath()
        frame_clip.addRoundedRect(frame, theme.RADIUS["md"], theme.RADIUS["md"])
        p.setClipPath(frame_clip)

        # Pass A: Re-blit exact wooden tabletops from room_{light,dark}.jpg ABOVE seated mascots' legs.
        bg_pix = _room_pixmap(mode, self.stage.isRightToLeft())
        room = self.stage._room_rect()
        if not bg_pix.isNull():
            desk_path = QPainterPath()
            review_desk = QPainterPath()
            for index, poly in enumerate(DESK_OCCLUDERS[key]):
                pts = [self.stage._to_stage(rx, ry) for rx, ry in poly]
                surface = review_desk if index == 3 else desk_path
                surface.moveTo(pts[0])
                for pt in pts[1:]:
                    surface.lineTo(pt)
                surface.closeSubpath()
            desk_path.addPath(review_desk)
            p.save()
            p.setClipPath(desk_path, Qt.ClipOperation.IntersectClip)
            p.drawPixmap(room, bg_pix, QRectF(bg_pix.rect()))
            # The central aisle is in front of the review desk but behind the
            # translation desk. Restore only the overlap with the rear tabletop.
            trip = self.stage._trips.get("terms")
            if trip and trip.from_right:
                actor = self.stage._seats["terms"]
                p.setClipPath(review_desk, Qt.ClipOperation.IntersectClip)
                actor.paint_sprite(p, QPointF(actor.x(), actor.y()))
            p.restore()

        # The night room only has a lectern. Draw a matching packing counter here.
        if key == "dark":
            p.save()
            p.translate(self.stage._to_stage(.812, .645))
            p.scale((-1 if self.isRightToLeft() else 1) * room.width() / 1600, room.height() / 900)
            p.setPen(QPen(theme.qcolor("#302522"), 2))
            for light, dark, points in (
                ("#79583e", "#60412f", [(-116, -14), (67, 58), (67, 130), (-116, 59)]),
                ("#654b35", "#473224", [(67, 58), (117, 34), (117, 107), (67, 130)]),
                ("#835c3f", "#4f3625", [(-120, -14), (121, 34), (121, 44), (67, 68), (-120, -4)]),
                ("#ad835d", "#856044", [(-120, -14), (-66, -38), (121, 34), (67, 58)]),
            ):
                panel = QPainterPath()
                panel.moveTo(*points[0])
                for point in points[1:]:
                    panel.lineTo(*point)
                panel.closeSubpath()
                grain = QLinearGradient(-100, 0, 100, 30)
                grain.setColorAt(0, theme.qcolor(light))
                grain.setColorAt(1, theme.qcolor(dark))
                p.setBrush(grain)
                p.drawPath(panel)
            p.setPen(QPen(theme.qcolor("#33664a36"), 1.2))
            for x in range(-111, -66, 8):
                y = -14 - (x + 120) * .44
                p.drawLine(QPointF(x, y), QPointF(x + 187, y + 72))
            p.restore()

        # The tools sit on the desk, above the occlusion mask.
        for sid in self.stage._seat_order:
            seat = self.stage._seats[sid]
            if seat.state.role in ("translate", "deliver"):
                seat.paint_desk_tools(p, mode)

        for sid, trip in self.stage._trips.items():
            if trip.target and trip.elapsed >= 0 and trip.transfer < 1:
                sender = self.stage._seats[sid]
                recipient = self.stage._seats[trip.target]
                t = trip.transfer
                start = self.stage._grip(sender)
                end = self.stage._grip(recipient)
                center = start * (1 - t) + end * t - QPointF(0, 19 * sin(pi * t))
                p.save()
                p.setOpacity(1 - _ease((t - .88) / .12))
                paint_manuscript(p, sender.state.role, center, sender._sprite_h)
                p.restore()

        # Pass B: Crisp floating pills, badges & empty-review note always stay above every desk.
        zf = QFont(self.font())
        zf.setPixelSize(theme.FONT_SIZES["caption"])
        zf.setWeight(QFont.Weight.DemiBold)
        p.setFont(zf)
        fm = p.fontMetrics()
        if self.stage._rev_count == 0 and self.stage._review_disabled_note:
            rx, ry, _ = ANCHORS[key]["review"][0]
            pt = self.stage._to_stage(rx + 0.02, ry + 0.01)
            tw = fm.horizontalAdvance(self.stage._review_disabled_note) + 20.0
            nrect = QRectF(pt.x() - tw / 2.0, pt.y() - 12.0, tw, 24.0)
            note_bg = color("bg-surface")
            note_bg.setAlpha(224)
            p.setBrush(note_bg)
            p.setPen(QPen(color("border-subtle"), 1.0))
            p.drawRoundedRect(nrect, 6.0, 6.0)
            p.setPen(color("text-muted"))
            p.drawText(nrect, Qt.AlignmentFlag.AlignCenter, self.stage._review_disabled_note)

        for sid in self.stage._seat_order:
            seat = self.stage._seats.get(sid)
            if seat is not None and not seat.isHidden() and not seat._pill_rect.isEmpty():
                seat.paint_pill_and_badge(p, QPointF(seat.x(), seat.y()), self.width())

        # Crisp outer viewport border
        p.setClipping(False)
        p.setPen(QPen(color("border-subtle"), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(frame, theme.RADIUS["md"], theme.RADIUS["md"])
        p.end()


class ChiefDeskTray(QAbstractButton):
    """Foreground Chief Editor's Desk manuscript dossier: click to open the full CAT Workbench."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.book_title = ""
        self.subtitle = ""
        self.delivered = False
        self.counts = [0] * 5
        self.percent = 0
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(56)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def update_tray(self, title: str, subtitle: str, *, delivered: bool,
                    counts: list[int], percent: int) -> None:
        self.book_title = title
        self.subtitle = subtitle
        self.delivered = delivered
        self.counts = list(counts)
        self.percent = max(0, min(100, int(percent)))
        acc = f"{title} · {subtitle} · {self.percent}%"
        self.setAccessibleName(acc)
        breakdown = i18n.tr("{name} · 已译 {a} · 锁定 {b} · 待核 {c} · 阻断 {d} · 未译 {e}",
                            name=title, **dict(zip("abcde", counts)))
        acc = f"{acc} · {breakdown}"
        self.setAccessibleName(acc)
        self.setAccessibleDescription(f"{breakdown} · {subtitle}")
        self.setToolTip(f"{breakdown}\n{subtitle}")
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        stage = self.parentWidget()
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right,
                           Qt.Key.Key_Up, Qt.Key.Key_Down) and hasattr(stage, "keyPressArrow"):
            if stage.keyPressArrow(event):
                return
        super().keyPressEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        self.update()
        stage = self.parentWidget()
        if hasattr(stage, "refresh_foreground"):
            stage.refresh_foreground()

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self.update()
        stage = self.parentWidget()
        if hasattr(stage, "refresh_foreground"):
            stage.refresh_foreground()

    def focusInEvent(self, event) -> None:  # noqa: N802
        super().focusInEvent(event)
        stage = self.parentWidget()
        if hasattr(stage, "refresh_foreground"):
            stage.refresh_foreground()

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        stage = self.parentWidget()
        if hasattr(stage, "refresh_foreground"):
            stage.refresh_foreground()

    def paintEvent(self, event) -> None:  # noqa: N802
        mode = style.current_theme()
        tokens = theme.tokens(mode)

        def color(key: str):
            return theme.qcolor(tokens[key])

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        hovered = self.underMouse()

        # Elevated white/graphite dossier card sitting on the foreground oak desk
        bg = color("bg-surface-raised" if hovered else "bg-surface")
        border_key = "success" if self.delivered else ("accent" if (hovered or self.hasFocus()) else "border-strong")
        p.setBrush(bg)
        p.setPen(QPen(color(border_key), 2.0 if (self.delivered or self.hasFocus()) else 1.2))
        p.drawRoundedRect(rect, theme.RADIUS["md"], theme.RADIUS["md"])

        rtl = self.isRightToLeft()
        icon_x = rect.right() - 42 if rtl else rect.left() + 10
        icon_rect = QRectF(icon_x, rect.center().y() - 16, 32, 32)
        tint = color("success-soft" if self.delivered else "accent-soft")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(tint)
        p.drawRoundedRect(icon_rect, 7, 7)
        ink = "success" if self.delivered else "accent"
        icons.icon("book-open", 20, ink).paint(p, icon_rect.adjusted(6, 6, -6, -6).toRect())
        arrow = "chevron-left" if rtl else "chevron-right"
        icons.icon(arrow, 16, ink).paint(p, QRectF(12 if rtl else self.width() - 28,
                                                 rect.center().y() - 8, 16, 16).toRect())

        text_left = rect.left() + (36 if rtl else 52)
        text_right = rect.right() - (52 if rtl else 36)
        align = (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter
        tf = QFont(self.font())
        tf.setPixelSize(theme.FONT_SIZES["body"])
        tf.setWeight(QFont.Weight.DemiBold)
        p.setFont(tf)
        p.setPen(color("text-primary"))
        title_rect = QRectF(text_left, rect.top() + 8, max(20.0, text_right - text_left), 19)
        elided_title = p.fontMetrics().elidedText(self.book_title, Qt.TextElideMode.ElideRight, int(title_rect.width()))
        p.drawText(title_rect, align, elided_title)

        sf = QFont(self.font())
        sf.setPixelSize(theme.FONT_SIZES["label"])
        sf.setWeight(QFont.Weight.Medium)
        p.setFont(sf)
        p.setPen(color("success" if self.delivered else "accent"))
        sub_rect = QRectF(text_left, rect.top() + 28, max(20.0, text_right - text_left), 17)
        elided_sub = p.fontMetrics().elidedText(self.subtitle, Qt.TextElideMode.ElideRight, int(sub_rect.width()))
        p.drawText(sub_rect, align, elided_sub)

        # Whole-book health is a partition, distinct from translation coverage.
        bar_w = text_right - text_left
        bar_rect = QRectF(text_left, rect.bottom() - 4, bar_w, 3)
        clip = QPainterPath()
        clip.addRoundedRect(bar_rect, 1.5, 1.5)
        p.save()
        p.setClipPath(clip)
        if rtl:
            p.translate(self.width(), 0)
            p.scale(-1, 1)
        total = max(1, sum(self.counts))
        palette = ("success", "accent", "warning", "danger", "border-subtle")
        cursor = self.width() - text_right if rtl else text_left
        for count, token in zip(self.counts, palette):
            if not count:
                continue
            seg_w = bar_w * (count / total)
            p.fillRect(QRectF(cursor, bar_rect.top(), seg_w + 0.5, bar_rect.height()), color(token))
            cursor += seg_w
        p.restore()
        p.end()


class _Parcel(QAbstractButton):
    """The carton in the courier's arms becomes a native button when it lands."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAccessibleName(i18n.tr("查看交付文件"))
        self.setToolTip(i18n.tr("查看交付文件"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide()

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self.click()
        else:
            stage = self.parentWidget()
            if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right,
                               Qt.Key.Key_Up, Qt.Key.Key_Down) and hasattr(stage, "keyPressArrow"):
                if stage.keyPressArrow(event):
                    return
            super().keyPressEvent(event)

    def paintEvent(self, event):  # noqa: N802
        with QPainter(self) as p:
            if self.isEnabled() and (self.underMouse() or self.hasFocus()):
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setPen(QPen(theme.qcolor(theme.tokens(style.current_theme())["accent"]), 2))
                p.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 10, 10)
                p.translate(0, -2)
            paint_parcel(p, self.width(), self.height(), self.isEnabled())


class StudioStage(QWidget):
    """Panoramic Living Editorial Studio floor hosting dynamic parallel mascot seats."""

    seatSelected = Signal(str)
    openWorkbenchRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(340)
        self._seats: dict[str, SeatOverlay] = {}
        self._seat_order: list[str] = []
        self._depth_order: list[str] = []
        self._selected_id = "translate-0"
        self._user_selected = False
        self._trans_count = 1
        self._rev_count = 0
        self._overflow_badge = ""
        self._overflow_seats = 0
        self._review_disabled_note = ""
        self._deliver_progress = 0.0
        self._trips: dict[str, _Trip] = {}
        self._delivered = False
        self._initial_projection = True
        self.overflow_badge = ""
        self._tray_target_page = "translate"
        self._clock = QElapsedTimer()
        self._clock.start()

        # Shared low-power animation timer: runs ONLY while stage is visible and motion is allowed.
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._advance_tick)

        # Pre-allocate fixed native seat pool (zero dynamic widget churn on events!)
        pool_ids = ("details", "terms",
                    "translate-0", "translate-1", "translate-2", "translate-3",
                    "translate-4", "translate-5",
                    "review-0", "review-1", "review-2", "review-3", "deliver")
        for sid in pool_ids:
            seat = SeatOverlay(sid, self)
            seat.clicked.connect(lambda _checked=False, key=sid: self.select_seat(key))
            seat.hide()
            self._seats[sid] = seat

        self._fg_layer = _ForegroundLayer(self)
        self.overview = Overview(self)
        self.chief_tray = ChiefDeskTray(self)
        self.parcel = _Parcel(self)
        self.parcel.clicked.connect(self.chief_tray.click)
        self.chief_tray.clicked.connect(lambda: self.openWorkbenchRequested.emit(self._tray_target_page))
        self.overview.raise_()
        self._zone_labels = {}

    # ---- Public projection API ---------------------------------------------
    def reset_task(self) -> None:
        """Reset transient seat selection and delivery animation state when switching jobs."""
        self._user_selected = False
        self._delivered = False
        self._initial_projection = True
        self._timer.stop()
        self._clock.restart()
        self._seat_order.clear()
        self._trips.clear()
        self.parcel.hide()
        for seat in self._seats.values():
            seat.cue = None
            seat.pose = ("rest", 0)
        self._deliver_progress = 0.0
        self._selected_id = "translate-0"

    def apply_projection(
        self,
        seats: list[SeatState],
        *,
        trans_count: int,
        rev_count: int,
        review_disabled_note: str,
        book_title: str,
        tray_subtitle: str,
        tray_target_page: str = "translate",
        delivered: bool,
        health_counts: list[int],
        percent: int,
        zone_labels: dict[str, str],
        overview: dict,
        overflow_badge: str = "",
        overflow_seats: int = 0,
        loading: bool = False,
    ) -> None:
        self._trans_count = max(1, min(6, int(trans_count)))
        self._rev_count = max(0, min(4, int(rev_count)))
        self._overflow_badge = str(overflow_badge or "")
        self.overflow_badge = self._overflow_badge
        self._overflow_seats = max(0, int(overflow_seats or 0))
        self._review_disabled_note = review_disabled_note
        self._tray_target_page = tray_target_page or "translate"
        self._zone_labels = zone_labels
        for page, fields in overview.items():
            self.overview.pages[page].present(*fields)
        was_delivered = self._delivered
        if self._initial_projection and not loading:
            # Reopening an already-delivered task shows the landed manuscript
            # without replaying the one-shot handoff; only a live transition
            # from not-delivered to delivered plays it.
            self._initial_projection = False
            was_delivered = delivered
            if delivered:
                self._deliver_progress = 1.0
        elif self._initial_projection and loading:
            was_delivered = delivered
        self._delivered = delivered
        self.chief_tray.update_tray(
            book_title, tray_subtitle, delivered=delivered,
            counts=health_counts, percent=percent,
        )

        tick = self._tick()
        visible_ids = []
        by_id = {s.seat_id: s for s in seats}
        active = next((s for s in seats if s.activity == "working"), None)
        for sid, trip in list(self._trips.items()):
            if sid not in by_id or (trip.target and trip.target not in by_id):
                del self._trips[sid]
        sender = recipient = None
        for sid, widget in self._seats.items():
            st = by_id.get(sid)
            if st is None:
                widget.cue = None
                widget.hide()
            else:
                old = widget.state
                if sid in self._seat_order:
                    # A pause can leave a previously built archive or glossary intact.
                    # Only pass those on when the next department starts.
                    advanced = active and ROLES.index(active.role) > ROLES.index(st.role)
                    finished = st.tone == "done" and st.role in ("translate", "review")
                    if st.activity == "working":
                        widget.cue = None
                        self._trips.pop(sid, None)
                    elif old.activity != "idle" and st.activity == "idle":
                        widget.cue = ("settle", tick)
                        if advanced or finished:
                            # One representative of a parallel team takes the manuscript.
                            target = active if advanced else next(
                                (s for s in seats
                                 if ROLES.index(s.role) > ROLES.index(st.role)
                                 and s.activity in ("working", "needs_chief")), None)
                            if target:
                                sender, recipient = sid, target.seat_id
                    elif sid != "deliver" and st.activity == "needs_chief" and old.activity != "needs_chief":
                        widget.cue = ("handoff", tick)
                widget.apply_state(st)
                widget.show()
                visible_ids.append(sid)
        self._seat_order = visible_ids
        if not self._user_selected:
            preferred = next(
                (s.seat_id for s in seats if s.activity == "needs_chief"),
                next((s.seat_id for s in seats if s.activity == "working"), None),
            )
            if preferred and preferred in by_id:
                self._selected_id = preferred
            elif "translate-0" in by_id:
                self._selected_id = "translate-0"
            elif visible_ids:
                self._selected_id = visible_ids[0]
        elif self._selected_id not in by_id and visible_ids:
            self._selected_id = visible_ids[0]
        self._sync_checked()

        if sender and recipient:
            self._dispatch(sender, recipient, tick)
        if delivered != was_delivered:
            self._trips.pop("deliver", None)
            self._deliver_progress = float(delivered)
            if delivered and self.isVisible() and not motion.reduced():
                self._dispatch("deliver", None, tick)
                self._deliver_progress = 0.

        description = " · ".join(filter(None, (
            self._zone_labels.get("translate"), self._overflow_badge,
            self._zone_labels.get("review"))))
        if self._review_disabled_note:
            description = f"{description} · {self._review_disabled_note}".strip(" ·")
        if self._delivered:
            description = f"{description} · {i18n.tr('已送达')}".strip(" ·")
        self.setAccessibleName(i18n.tr("译页翻译社"))
        self.setAccessibleDescription(description or i18n.tr("译页翻译社"))
        self._advance_tick(relayout=True)
        self.update()

    def refresh_foreground(self) -> None:
        self._fg_layer.update()

    def select_seat(self, seat_id: str) -> None:
        if seat_id not in self._seats or self._seats[seat_id].isHidden():
            return
        self._user_selected = True
        self._selected_id = seat_id
        self._sync_checked()
        self._layout_overlays()
        self.update()
        self._fg_layer.update()
        self.seatSelected.emit(seat_id)

    def selected_seat_id(self) -> str:
        return self._selected_id

    def selected_state(self) -> SeatState | None:
        seat = self._seats.get(self._selected_id)
        return seat.state if seat and not seat.isHidden() else None

    def move_seat_focus(self, current: SeatOverlay, step: int) -> None:
        visible = [self._seats[sid] for sid in self._seat_order if sid in self._seats]
        if current not in visible or len(visible) < 2:
            return
        nxt = visible[(visible.index(current) + step) % len(visible)]
        nxt.setFocus(Qt.FocusReason.TabFocusReason)

    def focus_order(self) -> list[QWidget]:
        """Visible keyboard hotzones in reading order."""
        ordered: list[QWidget] = [
            self._seats[sid] for sid in self._seat_order
            if sid in self._seats and not self._seats[sid].isHidden()
        ]
        if self.overview.isVisible():
            ordered.extend(
                button for button in (self.overview.pages.get("translate"),
                                      self.overview.pages.get("review"),
                                      self.overview.pages.get("deliver"))
                if button is not None and not button.isHidden()
            )
        if self.chief_tray.isVisible():
            ordered.append(self.chief_tray)
        if self.parcel.isVisible():
            ordered.append(self.parcel)
        return ordered

    def move_stage_focus(self, current: QWidget, step: int) -> None:
        ordered = self.focus_order()
        if current not in ordered or len(ordered) < 2:
            return
        nxt = ordered[(ordered.index(current) + step) % len(ordered)]
        nxt.setFocus(Qt.FocusReason.TabFocusReason)

    def keyPressArrow(self, event) -> bool:  # noqa: N802
        horizontal = event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right)
        vertical = event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
        if not (horizontal or vertical):
            return False
        step = 1 if event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down) else -1
        if self.isRightToLeft() and horizontal:
            step = -step
        current = QApplication.focusWidget() or self
        self.move_stage_focus(current, step)
        return True

    def _sync_checked(self) -> None:
        for sid, seat in self._seats.items():
            seat.setChecked(sid == self._selected_id)

    # ---- Timer lifecycle (zero CPU when hidden or reduced motion!) ---------
    def _dispatch(self, sid: str, target: str | None, tick: int) -> None:
        from_right = sid == "terms" and target is not None and self._seats[target].state.role == "translate"
        if from_right:
            # Receive at the aisle end of the shared table, clear of the other chairs.
            target = f"translate-{self._trans_count - 1}"
        # A short packing operation can finish while the proof is still en route.
        for incoming in self._trips.values():
            if incoming.target == sid:
                received = (incoming.start + incoming.travel
                            + incoming.transfer_frames)
                if received > tick:
                    tick = received
        seat = self._seats[sid]
        travel = {"details": 20, "terms": 30, "translate": 36, "review": 34, "deliver": 45}
        if target is None and seat.state.role == "deliver":
            # Whole delivery handoff: ~700 ms from carry to box on tray and back.
            self._trips[sid] = _Trip(
                None, tick, DELIVERY_TRAVEL_FRAMES,
                transfer_frames=DELIVERY_PLACE_FRAMES,
                return_travel=DELIVERY_RETURN_FRAMES,
            )
        else:
            self._trips[sid] = _Trip(target, tick, travel[seat.state.role],
                                     from_right=from_right)
        seat.cue = None

    def _advance_trips(self, tick: int) -> None:
        rtl = self.isRightToLeft()
        for sid, trip in list(self._trips.items()):
            seat = self._seats[sid]
            trip.elapsed = tick - trip.start
            if trip.elapsed < 0:
                if seat.pose[0] != "receive":
                    seat.pose = ("work", max(0, FRAME_COUNT + trip.elapsed))
                continue
            if trip.elapsed >= trip.duration:
                del self._trips[sid]
                seat.facing_left = rtl and seat.state.role in ("translate", "deliver")
                if trip.target is None and seat.state.role == "deliver":
                    # The delivery performance ends on the landed box; no lingering
                    # settle timer or leftover trip keeps the shared timer alive.
                    seat.cue = None
                    seat.pose = ("rest", 0)
                else:
                    seat.cue = ("doze", trip.start + trip.duration)
                    seat.advance(tick)
                continue
            seat.pose = trip.pose()
            if (trip.target
                    and trip.travel <= trip.elapsed < trip.travel + trip.transfer_frames):
                other = self._seats[trip.target]
                other.pose = ("receive", trip.elapsed - trip.travel)
                other.facing_left = rtl if trip.from_right else not rtl
            if not trip.target:
                self._deliver_progress = trip.transfer
        if self._delivered and "deliver" not in self._trips:
            self._deliver_progress = 1.
        self._layout_overlays()
        self.update()

    @staticmethod
    def _grip(seat: SeatOverlay) -> QPointF:
        h = seat._sprite_h
        side = -1 if seat.facing_left else 1
        bob = 4 * abs(sin(4 * pi * seat.pose[1] / FRAME_COUNT)) if seat.pose[0] == "carry" else 0
        return QPointF(seat.x() + seat.width() / 2 + side * .16 * h,
                       seat.y() + 28 + h * (110 - bob) / 160)

    def _tick(self) -> int:
        return self._clock.elapsed() * FPS // 1000

    def _advance_tick(self, *, relayout=False, visible=None) -> None:
        if visible is None:
            visible = self.isVisible()
        if not self._seat_order or not visible or motion.reduced():
            self._timer.stop()
            self._trips.clear()
            for seat in self._seats.values():
                seat.cue = None
                if seat.state.activity == "idle":
                    seat.pose = ("rest", 0)
                elif seat.state.activity == "working":
                    seat.pose = ("work", FRAME_COUNT // 2)
                else:
                    seat.pose = ("work", 0)
            self._deliver_progress = float(self._delivered)
            if visible:
                self._layout_overlays()
                self.update()
            return

        has_working = any(
            self._seats[sid].state.activity == "working"
            for sid in self._seat_order
            if sid in self._seats
        )
        if not has_working and not self._trips:
            # The shared timer exists only while a real working seat (or its
            # one-shot handoff trip) needs frames; idle/needs-chief are static.
            self._timer.stop()
            for sid in self._seat_order:
                seat = self._seats.get(sid)
                if seat is None:
                    continue
                seat.cue = None
                seat.pose = ("rest" if seat.state.activity == "idle" else "work", 0)
            if relayout:
                self._layout_overlays()
            self.update()
            return

        # Derive frames from elapsed time. A busy event loop skips a late pose
        # rather than stretching the handoff or replaying a backlog.
        tick = self._tick()
        wait = 0
        dirty = QRegion()
        for sid in self._seat_order:
            seat = self._seats[sid]
            previous = seat.pose
            delay = seat.advance(tick)
            if delay and (not wait or delay < wait):
                wait = delay
            if previous != seat.pose:
                pad = seat._sprite_h // 3
                dirty |= seat.geometry().adjusted(-pad, 8, pad, pad)

        if self._trips:
            self._advance_trips(tick)
            wait = 1 if self._trips else 0
            if not self._trips and not has_working:
                self._timer.stop()
                if relayout:
                    self._layout_overlays()
                self.update()
                return
        elif relayout:
            self._layout_overlays()
        elif not dirty.isEmpty():
            self.update(dirty)
        if not wait:
            self._timer.stop()
            return
        deadline = ((tick + wait) * 1000 + FPS - 1) // FPS
        self._timer.start(max(1, deadline - self._clock.elapsed()))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # showEvent marks the moment the stage becomes visible; resume the
        # shared timer even on QPA platforms where isVisible() lags inside it.
        self._advance_tick(relayout=True, visible=True)

    def stop_animations(self) -> None:
        self._timer.stop()
        self._trips.clear()
        for seat in self._seats.values():
            seat.cue = None
        self._deliver_progress = float(self._delivered)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.stop_animations()
        super().closeEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self.stop_animations()

    # ---- Geometry mapping from normalized room coords to stage pixels ------
    def _room_rect(self) -> QRectF:
        w, h = float(self.width()), float(self.height())
        if w <= 0 or h <= 0:
            return QRectF(0, 0, 1, 1)
        # Keep the desks in frame. Leave headroom above the rear seats for the
        # overview, and crop the foreground first in a short, wide window.
        aspect = 16.0 / 9.0
        rw = min(max(w, h * aspect), w / 0.84)
        rh = min(max(rw / aspect, h), rw * 0.70, h * 1.30)
        rear = 0.203 if style.current_theme() == "dark" else 0.283
        top = max(h - rh, (103 if self._show_overview() else 28) - rear * rh)
        return QRectF((w - rw) / 2.0, top, rw, rh)

    def _show_overview(self):
        return self.height() >= 400 and self.width() >= 610

    def _to_stage(self, rx: float, ry: float) -> QPointF:
        room = self._room_rect()
        nx = (1.0 - rx) if self.isRightToLeft() else rx
        return QPointF(room.left() + nx * room.width(), room.top() + ry * room.height())

    def _delivery_path(self, table):
        # In a cropped panorama the manuscript sits higher than the painted desk.
        # Stop at its visible edge so the tray cannot intercept the courier.
        room = self._room_rect()
        limit = (self.chief_tray.y() - room.top() - 10) / room.height()
        mx, my = table["deliver_mid"]
        ex, ey, _ = table["deliver_end"]
        return (mx, min(my, limit)), (ex, min(ey, limit))

    def _route(self, sid, trip, homes, table, room):
        hx, hy, hh = homes[sid]
        t = trip.distance
        if trip.target:
            tx, ty, th = homes[trip.target]
            # Leave the glossary desk from behind, round its far corner and
            # approach the translation team through the open central aisle.
            gap = .84 * th * room.height() / room.width()
            if trip.from_right:
                cx, cy = table["terms_corner"]
                path = QPainterPath(QPointF(hx, hy))
                path.quadTo(hx + .035, hy - .132, cx, cy)
                path.quadTo(max(cx + .056, tx + gap), cy, tx + gap, ty - .045)
                point = path.pointAtPercent(t)
                self._seats[sid].facing_left = (t > .70 or trip.transfer == 1) != self.isRightToLeft()
                return point.x(), point.y(), hh + (th - hh) * t
            # Stand one body width beside the receiving seat, never on top of it.
            ex, ey = tx - gap, ty - .012
            mx, my = (hx + ex) / 2, min(hy, ey) - .06
            if trip.target == "deliver":
                mx, my = ex, hy
            height = hh + (th - hh) * t
        else:
            (mx, my), (ex, ey) = self._delivery_path(table)
            # The first part rounds the counter. Most of the depth change is on the last leg.
            height = hh + (table["deliver_end"][2] - hh) * t * t
        inv = 1 - t
        x = inv * inv * hx + 2 * inv * t * mx + t * t * ex
        y = inv * inv * hy + 2 * inv * t * my + t * t * ey
        going_left = (ex < hx) if trip.elapsed < trip.travel else not trip.target
        if trip.transfer == 1:
            going_left = ex > hx
        self._seats[sid].facing_left = going_left != self.isRightToLeft()
        return x, y, height

    def _place_parcel(self, center, width):
        trip = self._trips.get("deliver")
        self.parcel.setVisible(self._delivered and (not trip or trip.elapsed >= 0))
        if self.parcel.isHidden():
            return
        t = self._deliver_progress
        courier = self._seats["deliver"]
        start = self._grip(courier)
        pos = start * (1 - t) + center * t - QPointF(0, sin(pi * t) * width * .36)
        size = round((1 - t) * courier._sprite_h * .54 + width * t)
        self.parcel.setGeometry(round(pos.x() - size / 2), round(pos.y() - size * .38), size, round(size * .76))
        landed = t == 1
        self.parcel.setEnabled(landed)
        self.parcel.setFocusPolicy(Qt.FocusPolicy.StrongFocus if landed else Qt.FocusPolicy.NoFocus)
        self.parcel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not landed)

    def _layout_overlays(self) -> None:
        room = self._room_rect()
        if room.width() < 20 or room.height() < 20:
            return
        mode = "dark" if style.current_theme() == "dark" else "light"
        table = ANCHORS[mode]

        # Position the manuscript before calculating the handoff destination.
        cx, cy = table["chief_desk"]
        center = self._to_stage(cx, cy)
        parcel_w = max(62, min(94, round(room.height() * .122)))
        trip = self._trips.get("deliver")
        space = (parcel_w + 4) * (trip.distance if trip and trip.transfer < 1 else self._deliver_progress)
        tray_w = min(328, round(room.width() * .31), self.width() - 32)
        tray_w = max(156, tray_w - round(space * .68))
        center.setX(center.x() + (.5 if self.isRightToLeft() else -.5) * space)
        self.chief_tray.setFixedWidth(tray_w)
        tx = max(12, min(self.width() - tray_w - 12, round(center.x() - tray_w / 2.0)))
        desk_bottom = min(self.height() - 10, round(room.bottom()) - 8)
        ty = min(desk_bottom - self.chief_tray.height(), round(center.y() - self.chief_tray.height() / 2.0))
        ty = max(12, ty)
        self.chief_tray.setGeometry(tx, ty, tray_w, self.chief_tray.height())

        side = -1 if self.isRightToLeft() else 1
        drop = QPointF(tx + tray_w / 2 + side * (tray_w / 2 + parcel_w / 2 + 4), ty + 24)
        placed: list[tuple[float, SeatOverlay]] = []
        homes = {}

        def place(seat_id: str, rx: float, ry: float, h_frac: float) -> None:
            seat = self._seats.get(seat_id)
            if seat is None or seat.isHidden():
                return
            trip = self._trips.get(seat_id)
            if trip and trip.elapsed >= 0:
                rx, ry, h_frac = self._route(seat_id, trip, homes, table, room)
            sprite_h = max(44, min(230 if seat_id == "deliver" else 148, round(room.height() * h_frac)))
            seat.set_sprite_height(sprite_h)
            # Keep the clickable hitbox tight to the mascot silhouette so adjacent seats
            # never steal each other's center-point clicks (pills paint in _ForegroundLayer).
            box_w = max(44, round(sprite_h * 0.94))
            box_h = sprite_h + 28
            pt = self._to_stage(rx, ry)
            x = max(4, min(self.width() - box_w - 4, round(pt.x() - box_w / 2.0)))
            y = max(4, min(self.height() - box_h - 4, round(pt.y() - box_h + 6)))
            seat.setGeometry(x, y, box_w, box_h)
            placed.append((ry, seat))

        homes.update(details=table["details"], terms=table["terms"], deliver=table["deliver_home"])

        # Extra seats must fit along the desk, not extend into the aisle or
        # behind another desk. The far end of each row uses smaller sprites.
        def dense_row(start, end, count):
            slots = []
            for i in range(count):
                t = i / (count - 1)
                x = start[0] + (end[0] - start[0]) * t
                y = start[1] + (end[1] - start[1]) * t
                slots.append((x, y, 0.112 + 0.012 * (t if end[1] > start[1] else 1 - t)))
            return slots

        # Center subset of seats nicely along the 4-seat translation table when concurrency < 4.
        t_anchors = table["translate"]
        if self._trans_count == 1:
            t_slots = (t_anchors[1],)
        elif self._trans_count == 2:
            t_slots = (t_anchors[1], t_anchors[2])
        elif self._trans_count <= len(t_anchors):
            t_slots = t_anchors[:self._trans_count]
        else:
            t_slots = dense_row(t_anchors[0], table["translate_end"], self._trans_count)
        for i, anchor in enumerate(t_slots):
            homes[f"translate-{i}"] = anchor

        r_anchors = table["review"]
        if self._rev_count > len(r_anchors):
            r_anchors = dense_row(*table["review_dense"], self._rev_count)
        for i, anchor in enumerate(r_anchors[:self._rev_count]):
            homes[f"review-{i}"] = anchor

        for sid, anchor in homes.items():
            place(sid, *anchor)

        # Depth-sort mascots back-to-front (painter's algorithm), refresh pill hit-rects, then raise occluders & tray!
        sorted_placed = sorted(placed, key=lambda item: item[0])
        order = [seat.seat_id for _ry, seat in sorted_placed]
        if order != self._depth_order:
            self._depth_order = order
            for _ry, seat in sorted_placed:
                seat.stackUnder(self._fg_layer)
        for _ry, seat in sorted_placed:
            lane_width = None
            if seat.state.role == "translate" and self._trans_count > 1:
                gaps = [abs(t_slots[i + 1][0] - t_slots[i][0])
                        for i in range(len(t_slots) - 1)]
                lane_width = (min(gaps) if gaps else 0.0) * room.width() - 3
            elif seat.state.role == "review" and self._rev_count > 1:
                gaps = [abs(r_anchors[i + 1][0] - r_anchors[i][0])
                        for i in range(min(self._rev_count - 1, len(r_anchors) - 1))]
                lane_width = (min(gaps) if gaps else 0.0) * room.width() - 3
            if seat.pose[0] in ("carry", "offer", "return"):
                seat._pill_rect = QRectF()
            else:
                seat.compute_pill_rect(self.width(), lane_width)

        # Give the selected assignment spare room on either side of its
        # anchor. Keep the short label if the expanded one would cover a peer.
        selected = self._seats.get(self._selected_id)
        if (selected and selected.state.role in ("translate", "review")
                and not selected._pill_rect.isEmpty() and not selected.isHidden()
                and selected.state.pill != selected._pill_text):
            short, original = selected._pill_text, selected._pill_rect
            expanded = selected.compute_pill_rect(self.width())
            peers = []
            for _, seat in sorted_placed:
                if seat is selected:
                    continue
                if not seat._pill_rect.isEmpty():
                    peers.append(seat._pill_rect.adjusted(-3, -2, 3, 2))
                # Keep the extra text off the adjacent mascot and alert badge.
                peers.append(QRectF(seat.geometry()).adjusted(0, 28, 0, 0))
            for offset in (0, -1, 1):
                expanded.moveCenter(original.center() + QPointF(
                    offset * ((expanded.width() - original.width()) / 2 + 4), 0))
                if (expanded.left() >= 4 and expanded.right() <= self.width() - 4
                        and not any(expanded.intersects(other) for other in peers)):
                    break
            else:
                selected._pill_text, selected._pill_rect = short, original

        # The end seat's floating label can otherwise cover the passing specialist.
        glossary = self._trips.get("terms")
        if glossary and glossary.from_right:
            receiver = self._seats[glossary.target]
            walker = self._seats["terms"].geometry().adjusted(0, 28, 0, 0)
            if receiver._pill_rect.intersects(QRectF(walker)):
                receiver._pill_rect = QRectF()

        self._fg_layer.setGeometry(self.rect())
        self._fg_layer.update()
        self._place_parcel(drop, parcel_w)
        self.overview.setVisible(self._show_overview())
        dock_w = min(740, self.width() - 32)
        self.overview.setGeometry((self.width() - dock_w) // 2, 10 if self.height() < 540 else 20, dock_w, 69)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        # Share click selection across both the mascot body and its wider floating pill label.
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for sid in reversed(self._seat_order):
                seat = self._seats.get(sid)
                if seat is not None and not seat.isHidden() and seat._pill_rect.contains(pos):
                    self.select_seat(sid)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.LayoutDirectionChange):
            # The theme name is committed after the stylesheet change.
            QTimer.singleShot(0, self, self._layout_overlays)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._layout_overlays()

    # ---- Paint room layer and delivery path ------
    def paintEvent(self, event) -> None:  # noqa: N802
        mode = style.current_theme()
        tokens = theme.tokens(mode)

        def color(key: str):
            return theme.qcolor(tokens[key])

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        frame = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(frame, theme.RADIUS["md"], theme.RADIUS["md"])
        p.save()
        p.setClipPath(clip)
        p.fillRect(self.rect(), color("bg-page"))
        room = self._room_rect()
        bg_pix = _room_pixmap(mode, self.isRightToLeft())
        if not bg_pix.isNull():
            if room.top() > 0:
                # Continue the empty back wall above the chairs on tall displays.
                source = QRectF(0, 0, bg_pix.width(), 1)
                p.drawPixmap(QRectF(room.left(), 0, room.width(), room.top() + 1), bg_pix, source)
            p.drawPixmap(room, bg_pix, QRectF(bg_pix.rect()))

        table = ANCHORS["dark" if mode == "dark" else "light"]

        # Subtle dotted delivery guide curve from Delivery counter to foreground Chief's Desk
        start = self._to_stage(*table["deliver_home"][:2])
        midpoint, destination = self._delivery_path(table)
        ctrl = self._to_stage(*midpoint)
        end = self._to_stage(*destination)
        path = QPainterPath(start)
        path.quadTo(ctrl, end)
        dash_col = color("success" if self._delivered else "text-muted")
        dash_col.setAlpha(155 if self._delivered else 85)
        pen = QPen(dash_col, 1.8, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        pen.setDashPattern([4.0, 5.0])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        # Layer 1: Paint all visible mascots unclipped in back-to-front depth order
        # (before _ForegroundLayer paints the wooden desk occluders & floating pills on top).
        for sid in self._depth_order:
            seat = self._seats.get(sid)
            if seat is not None and not seat.isHidden():
                seat.paint_sprite(p, QPointF(seat.x(), seat.y()))

        p.restore()
        p.end()
