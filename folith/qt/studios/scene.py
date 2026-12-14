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

#: Normalized (cx, foot_y, height_frac) anchors calibrated to room_light.jpg / room_dark.jpg.
ANCHORS = {
    "light": {
        "details": (0.145, 0.460, 0.132),
        "terms": (0.245, 0.405, 0.132),
        "translate": (
            (0.192, 0.678, 0.144),
            (0.272, 0.634, 0.142),
            (0.352, 0.590, 0.138),
            (0.430, 0.546, 0.136),
        ),
        "review": (
            (0.558, 0.440, 0.138),
            (0.634, 0.486, 0.138),
        ),
        "deliver_home": (0.752, 0.680, 0.148),
        "deliver_mid": (0.688, 0.785),
        "deliver_end": (0.622, 0.855, 0.154),
        "chief_desk": (0.500, 0.930),
        "zones": {
            "plan": (0.200, 0.160),
            "translate": (0.335, 0.768),
            "review": (0.595, 0.215),
            "deliver": (0.818, 0.495),
        },
    },
    "dark": {
        "details": (0.142, 0.402, 0.136),
        "terms": (0.252, 0.342, 0.136),
        "translate": (
            (0.196, 0.674, 0.148),
            (0.290, 0.620, 0.144),
            (0.384, 0.566, 0.140),
            (0.476, 0.512, 0.136),
        ),
        "review": (
            (0.672, 0.352, 0.142),
            (0.758, 0.408, 0.142),
        ),
        "deliver_home": (0.798, 0.642, 0.150),
        "deliver_mid": (0.715, 0.772),
        "deliver_end": (0.628, 0.852, 0.156),
        "chief_desk": (0.475, 0.930),
        "zones": {
            "plan": (0.198, 0.120),
            "translate": (0.370, 0.752),
            "review": (0.715, 0.145),
            "deliver": (0.835, 0.440),
        },
    },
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
    sample_source: str = ""
    sample_target: str = ""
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
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_SIZES["caption"])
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
        self.update()

    def set_sprite_height(self, height: int) -> None:
        clamped = max(44, min(148, int(height)))
        if clamped != self._sprite_h:
            self._sprite_h = clamped
            self.update()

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
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self.update()

    def set_handoff_phase(self, phase: float | None) -> None:
        self._handoff_phase = phase
        self.update()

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
        mode = style.current_theme()
        tokens = theme.tokens(mode)

        def color(key: str):
            return theme.qcolor(tokens[key])

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        w = self.width()
        mid = w / 2.0
        frame, bob = self._current_frame_and_bob()
        dpr = self.devicePixelRatioF()
        pix = portrait(self.state.role, self._sprite_h, dpr, mode, frame % FRAME_COUNT)
        pw = pix.deviceIndependentSize().width()
        ph = pix.deviceIndependentSize().height()

        # Pill floats cleanly above the mascot; sprite sits below it with feet near bottom.
        pill_h = 22.0
        sprite_top = pill_h + 6.0 + bob
        sprite_cy = sprite_top + ph * 0.52

        # Soft selection / hover aura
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

        # Contact shadow under feet
        shadow = color("text-primary")
        shadow.setAlpha(34 if mode == "light" else 70)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow)
        p.drawEllipse(QPointF(mid, sprite_top + ph - 3.0), pw * 0.34, 4.0)

        # Mascot sprite
        p.drawPixmap(QPointF(mid - pw / 2.0, sprite_top), pix)

        # Top frosted pill label (role / chapter / status)
        fm = self.fontMetrics()
        label_text = self.state.pill or self.state.title
        pill_w = min(float(w - 4), float(fm.horizontalAdvance(label_text) + 24))
        pill_rect = QRectF(mid - pill_w / 2.0, 2.0, pill_w, pill_h)
        bg = color("bg-surface")
        bg.setAlpha(236 if mode == "light" else 228)
        p.setBrush(bg)
        border_col = color("accent" if (selected or self.hasFocus()) else "border-strong")
        p.setPen(QPen(border_col, 1.8 if (selected or self.hasFocus()) else 1.0))
        p.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)

        rtl = self.isRightToLeft()
        dot_x = pill_rect.right() - 9.0 if rtl else pill_rect.left() + 9.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color(theme.STATUS_TONES.get(self.state.tone, "text-muted")))
        p.drawEllipse(QPointF(dot_x, pill_rect.center().y()), 3.0, 3.0)

        p.setPen(color("accent" if selected else "text-primary"))
        text_rect = pill_rect.adjusted(6.0 if rtl else 15.0, 0.0, -15.0 if rtl else -6.0, 0.0)
        elided = fm.elidedText(label_text, Qt.TextElideMode.ElideRight, max(0, int(text_rect.width())))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, elided)

        # Attention / completion badge pill on upper-right of sprite
        if self.state.badge:
            bf = QFont(self.font())
            bf.setPixelSize(theme.FONT_SIZES["micro"])
            bf.setWeight(QFont.Weight.Bold)
            p.setFont(bf)
            bfm = p.fontMetrics()
            bw = bfm.horizontalAdvance(self.state.badge) + 12.0
            bh = 18.0
            bx = min(float(w) - bw - 2.0, mid + pw * 0.22)
            by = sprite_top + 2.0
            brect = QRectF(bx, by, bw, bh)
            b_tone = theme.STATUS_TONES.get(self.state.badge_tone, "warning")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color(b_tone))
            p.drawRoundedRect(brect, bh / 2.0, bh / 2.0)
            p.setPen(color("text-on-status"))
            p.drawText(brect, Qt.AlignmentFlag.AlignCenter, self.state.badge)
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

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self.update()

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
    openWorkbenchRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(340)
        self._seats: dict[str, SeatOverlay] = {}
        self._seat_order: list[str] = []
        self._selected_id = "translate-0"
        self._user_selected = False
        self._trans_count = 1
        self._rev_count = 0
        self._review_disabled_note = ""
        self._deliver_progress = 0.0  # 0.0 = at delivery counter, 1.0 = handed off at Chief's Desk
        self._delivered = False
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

        self.chief_tray = ChiefDeskTray(self)
        self.chief_tray.clicked.connect(self.openWorkbenchRequested.emit)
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
        delivered: bool,
        health_counts: list[int],
        percent: int,
        zone_labels: dict[str, str] | None = None,
    ) -> None:
        self._trans_count = max(1, min(4, int(trans_count)))
        self._rev_count = max(0, min(2, int(rev_count)))
        self._review_disabled_note = review_disabled_note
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

    def select_seat(self, seat_id: str) -> None:
        if seat_id not in self._seats or self._seats[seat_id].isHidden():
            return
        self._user_selected = True
        self._selected_id = seat_id
        self._sync_checked()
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
            # Wider than 16:9: expand height slightly, bias bottom so foreground Chief Desk stays visible.
            rw = w
            rh = w / aspect
            return QRectF(0.0, h - rh, rw, rh)
        # Taller than 16:9: expand width slightly, centered horizontally.
        rh = h
        rw = h * aspect
        return QRectF((w - rw) / 2.0, 0.0, rw, rh)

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

        def place(seat_id: str, rx: float, ry: float, h_frac: float) -> None:
            seat = self._seats.get(seat_id)
            if seat is None or seat.isHidden():
                return
            sprite_h = max(48, round(room.height() * h_frac))
            seat.set_sprite_height(sprite_h)
            fm = seat.fontMetrics()
            pill_w = fm.horizontalAdvance(seat.state.pill or seat.state.title) + 30
            box_w = max(round(sprite_h * 1.45), pill_w + 10)
            box_h = sprite_h + 34
            pt = self._to_stage(rx, ry)
            x = max(4, min(self.width() - box_w - 4, round(pt.x() - box_w / 2.0)))
            y = max(4, min(self.height() - box_h - 4, round(pt.y() - box_h + 6)))
            seat.setGeometry(x, y, box_w, box_h)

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

        # Foreground Chief Editor's Desk manuscript dossier tray
        cx, cy = table["chief_desk"]
        center = self._to_stage(cx, cy)
        tray_w = max(276, min(370, self.width() - 32))
        self.chief_tray.setFixedWidth(tray_w)
        tx = max(12, min(self.width() - tray_w - 12, round(center.x() - tray_w / 2.0)))
        ty = max(self.height() - self.chief_tray.height() - 12, round(center.y() - self.chief_tray.height() / 2.0))
        ty = min(self.height() - self.chief_tray.height() - 10, ty)
        self.chief_tray.setGeometry(tx, ty, tray_w, self.chief_tray.height())
        self.chief_tray.raise_()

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

        # Clean architectural zone labels
        zf = QFont(self.font())
        zf.setPixelSize(theme.FONT_SIZES["caption"])
        zf.setWeight(QFont.Weight.DemiBold)
        p.setFont(zf)
        fm = p.fontMetrics()
        for key, (zx, zy) in table["zones"].items():
            text = self._zone_labels.get(key, "")
            if not text:
                continue
            pt = self._to_stage(zx, zy)
            tw = fm.horizontalAdvance(text) + 18.0
            th = 22.0
            zrect = QRectF(pt.x() - tw / 2.0, pt.y() - th / 2.0, tw, th)
            pill_bg = color("bg-surface")
            pill_bg.setAlpha(212 if mode == "light" else 204)
            p.setBrush(pill_bg)
            p.setPen(QPen(color("border-subtle"), 1.0))
            p.drawRoundedRect(zrect, 6.0, 6.0)
            p.setPen(color("text-secondary"))
            p.drawText(zrect, Qt.AlignmentFlag.AlignCenter, text)

        # Quiet empty-table note if independent review is disabled for this job
        if self._rev_count == 0 and self._review_disabled_note:
            rx, ry, _ = table["review"][0]
            pt = self._to_stage(rx + 0.03, ry - 0.03)
            tw = fm.horizontalAdvance(self._review_disabled_note) + 20.0
            nrect = QRectF(pt.x() - tw / 2.0, pt.y() - 12.0, tw, 24.0)
            pill_bg = color("bg-surface")
            pill_bg.setAlpha(210)
            p.setBrush(pill_bg)
            p.setPen(QPen(color("border-subtle"), 1.0))
            p.drawRoundedRect(nrect, 6.0, 6.0)
            p.setPen(color("text-muted"))
            p.drawText(nrect, Qt.AlignmentFlag.AlignCenter, self._review_disabled_note)

        # Foreground label above the Chief Editor's Desk tray
        chief_label = i18n.tr("总编席 · 你的办公桌")
        tw = fm.horizontalAdvance(chief_label) + 18.0
        crect = QRectF(
            self.chief_tray.geometry().center().x() - tw / 2.0,
            self.chief_tray.geometry().top() - 25.0,
            tw, 20.0,
        )
        pill_bg = color("bg-surface")
        pill_bg.setAlpha(224)
        p.setBrush(pill_bg)
        p.setPen(QPen(color("border-subtle"), 1.0))
        p.drawRoundedRect(crect, 10.0, 10.0)
        p.setPen(color("text-secondary"))
        p.drawText(crect, Qt.AlignmentFlag.AlignCenter, chief_label)
        p.restore()
        p.setPen(QPen(color("border-subtle"), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(frame, theme.RADIUS["md"], theme.RADIUS["md"])
        p.end()
