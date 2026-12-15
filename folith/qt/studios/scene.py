"""Living Editorial Studio panoramic stage: dynamic parallel seats and delivery handoff."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QTransform
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from folith.desktop import paths as desktop_paths
from .. import i18n, motion, style, theme
from .portrait import FRAME_COUNT, portrait

#: Normalized (cx, foot_y, height_frac) anchors calibrated to chair seats behind desks.
ANCHORS = {
    "light": {
        "details": (0.138, 0.462, 0.130),
        "terms": (0.233, 0.413, 0.130),
        "translate": (
            (0.197, 0.684, 0.142),
            (0.268, 0.641, 0.140),
            (0.338, 0.599, 0.138),
            (0.401, 0.561, 0.136),
        ),
        "review": (
            (0.548, 0.436, 0.136),
            (0.619, 0.484, 0.136),
        ),
        "deliver_home": (0.702, 0.695, 0.148),
        "deliver_mid": (0.642, 0.805),
        "deliver_end": (0.585, 0.896, 0.154),
        "chief_desk": (0.500, 0.935),
        "zones": {
            "plan": (0.190, 0.160),
            "translate": (0.355, 0.745),
            "review": (0.585, 0.215),
            "deliver": (0.810, 0.475),
        },
    },
    "dark": {
        "details": (0.114, 0.404, 0.136),
        "terms": (0.242, 0.339, 0.136),
        "translate": (
            (0.203, 0.692, 0.148),
            (0.294, 0.636, 0.144),
            (0.382, 0.582, 0.140),
            (0.469, 0.528, 0.136),
        ),
        "review": (
            (0.669, 0.356, 0.142),
            (0.752, 0.414, 0.142),
        ),
        "deliver_home": (0.812, 0.655, 0.150),
        "deliver_mid": (0.708, 0.785),
        "deliver_end": (0.585, 0.876, 0.156),
        "chief_desk": (0.468, 0.930),
        "zones": {
            "plan": (0.180, 0.118),
            "translate": (0.410, 0.740),
            "review": (0.710, 0.145),
            "deliver": (0.840, 0.425),
        },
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
    primary_cta: str = ""
    segment_index: int | None = None
    target_page: str = "translate"
    phase_offset: float = 0.0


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
        self._anim_tick = 0.0
        self._sprite_h = 84
        self._handoff_phase: float | None = None
        self._pill_rect = QRectF()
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
        self.state = state
        accessible = f"{state.title} · {state.pill}" if state.pill else state.title
        if state.badge:
            accessible = f"{accessible} · {state.badge}"
        self.setText(accessible)
        self.setAccessibleName(accessible)
        self.setToolTip(f"{accessible}\n{state.scope}".strip())
        self.update()

    def set_tick(self, tick: float) -> None:
        self._anim_tick = tick

    def set_sprite_height(self, height: int) -> None:
        clamped = max(44, min(148, int(height)))
        if clamped != self._sprite_h:
            self._sprite_h = clamped

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            stage = self.parentWidget()
            if hasattr(stage, "move_seat_focus"):
                step = 1 if event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down) else -1
                if self.isRightToLeft() and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                    step = -step
                stage.move_seat_focus(self, step)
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

    def set_handoff_phase(self, phase: float | None) -> None:
        self._handoff_phase = phase

    def _current_frame_and_bob(self) -> tuple[int, float]:
        reduced = motion.reduced()
        if self._handoff_phase is not None and not reduced:
            phase = (self._handoff_phase * 2.0) % 1.0
            frame = min(FRAME_COUNT - 1, int(phase * FRAME_COUNT))
            bob = -3.0 * abs(math.sin(self._handoff_phase * math.pi * 4.0))
            return frame, bob
        act = self.state.activity
        if act == "working":
            if reduced:
                return 2, 0.0
            phase = (self._anim_tick * 1.45 + self.state.phase_offset) % 1.0
            seq = (0, 1, 2, 2, 3)
            frame = seq[min(len(seq) - 1, int(phase * len(seq)))]
            bob = -2.0 * math.sin(phase * math.pi)
            return frame, bob
        if act == "needs_chief":
            return (0, 0.0) if reduced else (0, -1.2 * abs(math.sin(self._anim_tick * 2.2)))
        if reduced:
            return 0, 0.0
        # Gentle, ultra-calm breathing idle (~3.5s period).
        bob = -1.2 * (0.5 + 0.5 * math.sin(self._anim_tick * 1.8 + self.state.phase_offset * 6.28))
        return 0, bob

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
        frame, bob = self._current_frame_and_bob()
        dpr = self.devicePixelRatioF()
        pix = portrait(self.state.role, self._sprite_h, dpr, mode, frame % FRAME_COUNT)
        pw = pix.deviceIndependentSize().width()
        ph = pix.deviceIndependentSize().height()

        pill_h = 22.0
        sprite_top = pill_h + 6.0 + bob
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

        if self.state.role == "deliver":
            shadow = color("text-primary")
            shadow.setAlpha(34 if mode == "light" else 70)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(shadow)
            p.drawEllipse(QPointF(mid, sprite_top + ph - 3.0), pw * 0.34, 4.0)

        p.drawPixmap(QPointF(mid - pw / 2.0, sprite_top), pix)
        p.restore()

    def compute_pill_rect(self, stage_w: int) -> QRectF:
        """Compute the exact stage-local floating pill rectangle for painting & click hit-testing."""
        fm = self.fontMetrics()
        label_text = self.state.pill or self.state.title
        pill_h = 24.0
        max_pill_w = max(48.0, min(192.0, float(stage_w - 8)))
        pill_w = min(max_pill_w, float(fm.horizontalAdvance(label_text) + 24))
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
        label_text = self.state.pill or self.state.title
        pill_rect = self.compute_pill_rect(stage_w)
        pill_h = pill_rect.height()
        bg = color("bg-surface")
        bg.setAlpha(242 if selected else (218 if mode == "light" else 212))
        p.setBrush(bg)
        if selected or self.hasFocus():
            border_col = color("accent")
            border_w = 1.8
        elif self.state.tone in ("attention", "error"):
            border_col = color(theme.STATUS_TONES[self.state.tone])
            border_w = 1.3
        else:
            border_col = color("border-subtle")
            border_w = 1.0
        p.setPen(QPen(border_col, border_w))
        p.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)

        rtl = self.isRightToLeft()
        dot_x = pill_rect.right() - 9.5 if rtl else pill_rect.left() + 9.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color(theme.STATUS_TONES.get(self.state.tone, "text-muted")))
        p.drawEllipse(QPointF(dot_x, pill_rect.center().y()), 3.2, 3.2)

        p.setPen(color("accent" if selected else "text-primary"))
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
            bx = max(4.0, min(float(stage_w) - bw - 4.0, center_x + self._sprite_h * 0.24))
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
        if not bg_pix.isNull():
            room = self.stage._room_rect()
            desk_path = QPainterPath()
            for poly in DESK_OCCLUDERS[key]:
                pts = [self.stage._to_stage(rx, ry) for rx, ry in poly]
                desk_path.moveTo(pts[0])
                for pt in pts[1:]:
                    desk_path.lineTo(pt)
                desk_path.closeSubpath()
            p.save()
            p.setClipPath(desk_path, Qt.ClipOperation.IntersectClip)
            p.drawPixmap(room, bg_pix, QRectF(bg_pix.rect()))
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
            if seat is not None and not seat.isHidden():
                seat.paint_pill_and_badge(p, QPointF(seat.x(), seat.y()), self.width())

        # Foreground label above Chief Editor's Desk tray
        p.setFont(zf)
        chief_label = i18n.tr("总编席 · 你的办公桌")
        tw = fm.horizontalAdvance(chief_label) + 18.0
        crect = QRectF(
            self.stage.chief_tray.geometry().center().x() - tw / 2.0,
            self.stage.chief_tray.geometry().top() - 25.0,
            tw, 20.0,
        )
        pill_bg = color("bg-surface")
        pill_bg.setAlpha(232)
        p.setBrush(pill_bg)
        p.setPen(QPen(color("border-subtle"), 1.0))
        p.drawRoundedRect(crect, 10.0, 10.0)
        p.setPen(color("text-secondary"))
        p.drawText(crect, Qt.AlignmentFlag.AlignCenter, chief_label)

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
        self.counts = [0, 0, 0, 0, 1]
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
        self.counts = list(counts) if sum(counts) > 0 else [0, 0, 0, 0, 1]
        self.percent = max(0, min(100, int(percent)))
        acc = f"{title} · {subtitle} · {self.percent}%"
        self.setAccessibleName(acc)
        self.setToolTip(acc)
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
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

        # Left document glyph box
        icon_rect = QRectF(rect.left() + 10, rect.center().y() - 16, 32, 32)
        tint = color("success-soft" if self.delivered else "accent-soft")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(tint)
        p.drawRoundedRect(icon_rect, 7, 7)
        ink = color("success" if self.delivered else "accent")
        p.setPen(QPen(ink, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        doc = icon_rect.adjusted(9, 7, -9, -7)
        p.drawRoundedRect(doc, 2, 2)
        p.drawLine(QPointF(doc.left() + 3, doc.top() + 5), QPointF(doc.right() - 3, doc.top() + 5))
        p.drawLine(QPointF(doc.left() + 3, doc.top() + 9), QPointF(doc.right() - 3, doc.top() + 9))
        p.drawLine(QPointF(doc.left() + 3, doc.top() + 13), QPointF(doc.right() - 6, doc.top() + 13))

        # Middle text: manuscript title + subtitle
        bar_w = 88.0
        text_left = icon_rect.right() + 10.0
        text_right = rect.right() - bar_w - 18.0
        tf = QFont(self.font())
        tf.setPixelSize(theme.FONT_SIZES["body"])
        tf.setWeight(QFont.Weight.DemiBold)
        p.setFont(tf)
        p.setPen(color("text-primary"))
        title_rect = QRectF(text_left, rect.top() + 8, max(20.0, text_right - text_left), 19)
        elided_title = p.fontMetrics().elidedText(self.book_title, Qt.TextElideMode.ElideRight, int(title_rect.width()))
        p.drawText(title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_title)

        sf = QFont(self.font())
        sf.setPixelSize(theme.FONT_SIZES["caption"])
        sf.setWeight(QFont.Weight.Medium)
        p.setFont(sf)
        p.setPen(color("success" if self.delivered else "accent"))
        sub_rect = QRectF(text_left, rect.top() + 28, max(20.0, text_right - text_left), 17)
        elided_sub = p.fontMetrics().elidedText(self.subtitle, Qt.TextElideMode.ElideRight, int(sub_rect.width()))
        p.drawText(sub_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_sub)

        # Right compact stacked book-health bar + percentage
        bx = rect.right() - bar_w - 12.0
        by = rect.center().y() + 2.0
        p.setPen(color("text-secondary"))
        p.drawText(QRectF(bx, rect.top() + 9, bar_w, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   f"{self.percent}%")
        bar_rect = QRectF(bx, by + 4.0, bar_w, 7.0)
        clip = QPainterPath()
        clip.addRoundedRect(bar_rect, 3.5, 3.5)
        p.save()
        p.setClipPath(clip)
        total = max(1, sum(self.counts))
        palette = ("success", "accent", "warning", "danger", "border-subtle")
        cursor = bx
        for count, token in zip(self.counts, palette):
            if not count:
                continue
            seg_w = bar_w * (count / total)
            p.fillRect(QRectF(cursor, bar_rect.top(), seg_w + 0.5, bar_rect.height()), color(token))
            cursor += seg_w
        p.restore()
        p.end()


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
        self._review_disabled_note = ""
        self._deliver_progress = 0.0  # 0.0 = at delivery counter, 1.0 = handed off at Chief's Desk
        self._delivered = False
        self._tray_target_page = "translate"
        self._tick = 0.0
        self._motion = motion.Motion(self)

        # Shared low-power animation timer: runs ONLY while stage is visible and motion is allowed.
        self._timer = QTimer(self)
        self._timer.setInterval(85)  # ~12 fps, lightweight local redraws
        self._timer.timeout.connect(self._advance_tick)

        # Pre-allocate fixed native seat pool (zero dynamic widget churn on events!)
        pool_ids = ("details", "terms",
                    "translate-0", "translate-1", "translate-2", "translate-3",
                    "review-0", "review-1", "deliver")
        for sid in pool_ids:
            seat = SeatOverlay(sid, self)
            seat.clicked.connect(lambda _checked=False, key=sid: self.select_seat(key))
            seat.hide()
            self._seats[sid] = seat

        self._fg_layer = _ForegroundLayer(self)
        self.chief_tray = ChiefDeskTray(self)
        self.chief_tray.clicked.connect(lambda: self.openWorkbenchRequested.emit(self._tray_target_page))
        self._zone_labels = {
            "plan": i18n.tr("建档 · 术语"),
            "translate": i18n.tr("翻译工区"),
            "review": i18n.tr("审校工区"),
            "deliver": i18n.tr("交付台"),
        }

    # ---- Public projection API ---------------------------------------------
    def reset_task(self) -> None:
        """Reset transient seat selection and delivery animation state when switching jobs."""
        self._user_selected = False
        self._delivered = False
        self._motion.stop("deliver-handoff")
        self._deliver_progress = 0.0
        self._seats["deliver"].set_handoff_phase(None)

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
        zone_labels: dict[str, str] | None = None,
    ) -> None:
        self._trans_count = max(1, min(4, int(trans_count)))
        self._rev_count = max(0, min(2, int(rev_count)))
        self._review_disabled_note = review_disabled_note
        self._tray_target_page = tray_target_page or "translate"
        if zone_labels:
            self._zone_labels.update(zone_labels)
        was_delivered = self._delivered
        self._delivered = delivered
        self.chief_tray.update_tray(
            book_title, tray_subtitle, delivered=delivered,
            counts=health_counts, percent=percent,
        )

        visible_ids = []
        by_id = {s.seat_id: s for s in seats}
        for sid, widget in self._seats.items():
            st = by_id.get(sid)
            if st is None:
                widget.hide()
            else:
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

        if delivered and not was_delivered:
            self.play_delivery_handoff()
        elif not delivered and self._deliver_progress > 0.0:
            self._motion.stop("deliver-handoff")
            self._deliver_progress = 0.0

        self._layout_overlays()
        self._sync_timer()
        self.update()

    def refresh_foreground(self) -> None:
        self._fg_layer.update()

    def select_seat(self, seat_id: str) -> None:
        if seat_id not in self._seats or self._seats[seat_id].isHidden():
            return
        self._user_selected = True
        self._selected_id = seat_id
        self._sync_checked()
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

    def play_delivery_handoff(self) -> None:
        """Animate the Delivery mascot walking from the counter to the Chief's Desk."""
        self._motion.animate(
            "deliver-handoff", 0.0, 1.0, self._set_deliver_progress, kind="studio-action"
        )

    def _set_deliver_progress(self, value: float) -> None:
        self._deliver_progress = max(0.0, min(1.0, float(value)))
        moving = 0.0 < self._deliver_progress < 1.0
        self._seats["deliver"].set_handoff_phase(self._deliver_progress if moving else None)
        self._layout_overlays()
        self.update()

    def _sync_checked(self) -> None:
        for sid, seat in self._seats.items():
            seat.setChecked(sid == self._selected_id)

    # ---- Timer lifecycle (zero CPU when hidden or reduced motion!) ---------
    def _needs_animation(self) -> bool:
        if not self.isVisible() or motion.reduced():
            return False
        return any(
            not seat.isHidden() and seat.state.activity in ("working", "needs_chief", "idle")
            for seat in self._seats.values()
        )

    def _sync_timer(self) -> None:
        if self._needs_animation():
            any_working = any(
                not seat.isHidden() and seat.state.activity == "working"
                for seat in self._seats.values()
            )
            interval = 85 if any_working else 240
            if self._timer.interval() != interval:
                self._timer.setInterval(interval)
            if not self._timer.isActive():
                self._timer.start()
        elif self._timer.isActive():
            self._timer.stop()

    def _advance_tick(self) -> None:
        self._tick += self._timer.interval() / 1000.0
        for seat in self._seats.values():
            if not seat.isHidden():
                seat.set_tick(self._tick)
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._layout_overlays()
        self._sync_timer()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    # ---- Geometry mapping from normalized room coords to stage pixels ------
    def _room_rect(self) -> QRectF:
        w, h = float(self.width()), float(self.height())
        if w <= 0 or h <= 0:
            return QRectF(0, 0, 1, 1)
        aspect = 16.0 / 9.0
        if w / h > aspect:
            # Wider than 16:9 (e.g. narrow stacked layout): crop gently at top & bottom so
            # back-row seats stay aligned with their chairs without hitting the top edge.
            rw = w
            rh = w / aspect
            y_off = max(h - rh, -0.22 * rh)
            return QRectF(0.0, y_off, rw, rh)
        # Narrow / tall stage (e.g. 1024x900): cap horizontal zoom so the active desk span
        # rx in [0.09, 0.91] always stays inside the viewport with zero seat pile-up.
        max_rw = w / 0.82
        rw = min(h * aspect, max_rw)
        rh = rw / aspect
        return QRectF((w - rw) / 2.0, (h - rh) / 2.0, rw, rh)

    def _to_stage(self, rx: float, ry: float) -> QPointF:
        room = self._room_rect()
        nx = (1.0 - rx) if self.isRightToLeft() else rx
        return QPointF(room.left() + nx * room.width(), room.top() + ry * room.height())

    def _deliver_anchor(self, table: dict) -> tuple[float, float, float]:
        hx, hy, hh = table["deliver_home"]
        mx, my = table["deliver_mid"]
        ex, ey, eh = table["deliver_end"]
        t = self._deliver_progress
        inv = 1.0 - t
        rx = inv * inv * hx + 2 * inv * t * mx + t * t * ex
        ry = inv * inv * hy + 2 * inv * t * my + t * t * ey
        rh = hh + (eh - hh) * t
        return rx, ry, rh

    def _layout_overlays(self) -> None:
        room = self._room_rect()
        if room.width() < 20 or room.height() < 20:
            return
        mode = "dark" if style.current_theme() == "dark" else "light"
        table = ANCHORS[mode]

        placed: list[tuple[float, SeatOverlay]] = []

        def place(seat_id: str, rx: float, ry: float, h_frac: float) -> None:
            seat = self._seats.get(seat_id)
            if seat is None or seat.isHidden():
                return
            sprite_h = max(44, round(room.height() * h_frac))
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

        place("details", *table["details"])
        place("terms", *table["terms"])

        # Center subset of seats nicely along the 4-seat translation table when concurrency < 4.
        t_anchors = table["translate"]
        if self._trans_count == 1:
            t_slots = (t_anchors[1],)
        elif self._trans_count == 2:
            t_slots = (t_anchors[1], t_anchors[2])
        elif self._trans_count == 3:
            t_slots = (t_anchors[0], t_anchors[1], t_anchors[2])
        else:
            t_slots = t_anchors
        for i, anchor in enumerate(t_slots):
            place(f"translate-{i}", *anchor)

        r_anchors = table["review"]
        for i in range(self._rev_count):
            place(f"review-{i}", *r_anchors[i])

        place("deliver", *self._deliver_anchor(table))

        # Depth-sort mascots back-to-front (painter's algorithm), refresh pill hit-rects, then raise occluders & tray!
        sorted_placed = sorted(placed, key=lambda item: item[0])
        self._depth_order = [seat.seat_id for _ry, seat in sorted_placed]
        for _ry, seat in sorted_placed:
            seat.raise_()
            seat.compute_pill_rect(self.width())

        # Foreground Chief Editor's Desk manuscript dossier tray — anchored to the wooden desk!
        cx, cy = table["chief_desk"]
        center = self._to_stage(cx, cy)
        tray_w = max(276, min(370, self.width() - 32))
        self.chief_tray.setFixedWidth(tray_w)
        tx = max(12, min(self.width() - tray_w - 12, round(center.x() - tray_w / 2.0)))
        desk_bottom = min(self.height() - 10, round(room.bottom()) - 8)
        ty = min(desk_bottom - self.chief_tray.height(), round(center.y() - self.chief_tray.height() / 2.0))
        ty = max(12, ty)
        self.chief_tray.setGeometry(tx, ty, tray_w, self.chief_tray.height())

        self._fg_layer.setGeometry(self.rect())
        self._fg_layer.raise_()
        self._fg_layer.update()
        self.chief_tray.raise_()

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

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._layout_overlays()

    # ---- Paint room layer + subtle zone labels + delivery dotted path ------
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
            p.drawPixmap(room, bg_pix, QRectF(bg_pix.rect()))

        table = ANCHORS["dark" if mode == "dark" else "light"]

        # Subtle dotted delivery guide curve from Delivery counter to foreground Chief's Desk
        start = self._to_stage(*table["deliver_home"][:2])
        ctrl = self._to_stage(*table["deliver_mid"])
        end = self._to_stage(*table["deliver_end"][:2])
        path = QPainterPath(start)
        path.quadTo(ctrl, end)
        dash_col = color("success" if self._delivered else "text-muted")
        dash_col.setAlpha(155 if self._delivered else 85)
        pen = QPen(dash_col, 1.8, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        pen.setDashPattern([4.0, 5.0])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        # Subtle borderless architectural zone labels blended directly onto the floor/walls
        zf = QFont(self.font())
        zf.setPixelSize(theme.FONT_SIZES["label"])
        zf.setWeight(QFont.Weight.DemiBold)
        p.setFont(zf)
        fm = p.fontMetrics()
        for key, (zx, zy) in table["zones"].items():
            text = self._zone_labels.get(key, "")
            if not text:
                continue
            pt = self._to_stage(zx, zy)
            if pt.y() < 16 or pt.y() > self.height() - 16:
                continue
            tw = fm.horizontalAdvance(text) + 12.0
            th = 20.0
            zrect = QRectF(pt.x() - tw / 2.0, pt.y() - th / 2.0, tw, th)
            ink = color("text-secondary")
            ink.setAlpha(185 if mode == "light" else 205)
            p.setPen(ink)
            p.drawText(zrect, Qt.AlignmentFlag.AlignCenter, text)

        # Layer 1: Paint all visible mascots unclipped in back-to-front depth order
        # (before _ForegroundLayer paints the wooden desk occluders & floating pills on top).
        for sid in self._depth_order:
            seat = self._seats.get(sid)
            if seat is not None and not seat.isHidden():
                seat.paint_sprite(p, QPointF(seat.x(), seat.y()))

        p.restore()
        p.end()
