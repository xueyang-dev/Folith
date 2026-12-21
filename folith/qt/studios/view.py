"""Pure PySide6 single-canvas studio view for the Living Editorial Studio (#945).

This is the step-2 drawing surface only.  It consumes an immutable
:class:`~folith.qt.studios.projection.StudioSnapshot` and draws the five-zone
office plus a right-hand inspector drawer.  Each seat has an equivalent native
``QAbstractButton`` hotspot (Tab / arrow keys, screen-reader accessible text).

It deliberately does **not** wire preferences, task navigation or the CAT
workbench; those belong to later slices.  It imports no business core module and
performs no model or disk writes.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from PySide6.QtCore import QEvent, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

from .. import i18n, motion, style as style_module, theme
from .projection import (
    HINT_DELIVERY_BLOCKED,
    HINT_DELIVERY_READY,
    HINT_FAILED,
    HINT_NONE,
    HINT_PENDING_APPROVAL,
    HINT_REVIEW_NEEDED,
    HINT_BLOCKING,
    HINT_TERMS_CONFLICT,
    HINT_TERMS_LOCKED,
    HINT_TERMS_PENDING,
    ROLE_ARCHIVIST,
    ROLE_CHIEF,
    ROLE_DELIVERER,
    ROLE_LABELS,
    ROLE_REVIEWER,
    ROLE_TERMINOLOGIST,
    ROLE_TRANSLATOR,
    STATE_IDLE,
    STATE_NEEDS_CHIEF,
    STATE_WORKING,
    StudioSeat,
    StudioSnapshot,
    StudioZone,
    ZONE_CHIEF,
    ZONE_DELIVERY,
    ZONE_ORDER,
    ZONE_PLANNING,
    ZONE_REVIEWERS,
    ZONE_TITLES,
    ZONE_TRANSLATORS,
    build_studio_snapshot,
)

__all__ = [
    "INSPECTOR_WIDTH",
    "NARROW_BREAKPOINT",
    "PEAK_FRAME",
    "SPRITE_FRAME_COUNT",
    "STUDIO_RESOURCES_DIR",
    "TIMER_INTERVAL_MS",
    "InspectorDrawer",
    "SeatHotspot",
    "StudioView",
    "load_sprite_sheet",
    "sprite_sheet_path",
]

#: ~14.3 fps: inside the 12–15 fps shared-timer contract.
TIMER_INTERVAL_MS = 70
NARROW_BREAKPOINT = 980
INSPECTOR_WIDTH = 320
SPRITE_FRAME_COUNT = 4
#: Working reduced-motion frame: the peak pose of the 4-frame loop.
PEAK_FRAME = 2
STUDIO_RESOURCES_DIR = (
    Path(__file__).resolve().parents[2] / "resources" / "studio"
)

_ROLE_SHEETS = {
    ROLE_ARCHIVIST: "archivist_sheet.png",
    ROLE_TERMINOLOGIST: "terminologist_sheet.png",
    ROLE_TRANSLATOR: "translator_sheet.png",
    ROLE_REVIEWER: "reviewer_sheet.png",
    ROLE_DELIVERER: "deliverer_sheet.png",
    ROLE_CHIEF: "chief_sheet.png",
}
_ROLE_GLYPH = {
    ROLE_ARCHIVIST: "档",
    ROLE_TERMINOLOGIST: "术",
    ROLE_TRANSLATOR: "译",
    ROLE_REVIEWER: "审",
    ROLE_DELIVERER: "交",
    ROLE_CHIEF: "编",
}
_ROLE_TONE = {
    ROLE_ARCHIVIST: ("accent-soft", "accent"),
    ROLE_TERMINOLOGIST: ("success-soft", "success"),
    ROLE_TRANSLATOR: ("accent-soft", "accent"),
    ROLE_REVIEWER: ("info-soft", "info"),
    ROLE_DELIVERER: ("warning-soft", "warning"),
    ROLE_CHIEF: ("bg-surface-sunken", "text-primary"),
}
_STATE_LABELS = {
    STATE_WORKING: "工作中",
    STATE_IDLE: "待机中",
    STATE_NEEDS_CHIEF: "需总编拍板",
}
_TONE_TOKENS = {
    "danger": ("danger-soft", "danger"),
    "warning": ("warning-soft", "warning"),
    "success": ("success-soft", "success"),
    "info": ("info-soft", "info"),
    "neutral": ("bg-surface-sunken", "text-secondary"),
}
_SPRITE_CACHE: Dict[str, QPixmap] = {}


def sprite_sheet_path(role: str, resources_dir: Path | str | None = None) -> Path:
    root = Path(resources_dir) if resources_dir is not None else STUDIO_RESOURCES_DIR
    return root / _ROLE_SHEETS.get(str(role or ""), f"{role}_sheet.png")


def load_sprite_sheet(role: str, resources_dir: Path | str | None = None) -> Optional[QPixmap]:
    """Load the shared 4-frame sheet for *role*; None -> vector placeholder."""
    path = sprite_sheet_path(role, resources_dir)
    if not path.is_file():
        return None
    key = str(path)
    cached = _SPRITE_CACHE.get(key)
    if cached is not None:
        return cached
    pixmap = QPixmap(str(path))
    if pixmap.isNull():
        return None
    _SPRITE_CACHE[key] = pixmap
    return pixmap


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _tokens() -> Dict[str, str]:
    return theme.tokens(style_module.current_theme())


def _font(pixel_size: int, *, bold: bool = False) -> QFont:
    font = QFont(style_module.font_for(style_module.current_theme()))
    font.setPixelSize(max(8, int(pixel_size)))
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def _draw_text(painter: QPainter, rect: QRectF, text: str, *,
               font: QFont, color: str, align: int = int(
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
               elide: bool = True) -> None:
    value = str(text or "")
    if not value:
        return
    if elide and rect.width() > 0:
        metrics = QFontMetrics(font)
        value = metrics.elidedText(
            value, Qt.TextElideMode.ElideRight, max(0, int(rect.width())))
    painter.setFont(font)
    painter.setPen(QPen(theme.qcolor(color), 1))
    painter.drawText(rect, align, value)


def _chapter_phrase(seat: StudioSeat) -> str:
    raw = _text(seat.chapter_range)
    if not raw and seat.section_ids:
        raw = seat.section_ids[0] if len(seat.section_ids) == 1 else (
            f"{seat.section_ids[0]}–{seat.section_ids[-1]}")
    if raw:
        match = re.fullmatch(
            r"(?:ch(?:apter)?\.?\s*)?(\d+)\s*(?:[-–—~至到]|to)\s*"
            r"(?:ch(?:apter)?\.?\s*)?(\d+)",
            raw, re.IGNORECASE)
        if match:
            return f"第 {match.group(1)} 至 {match.group(2)} 章"
        if raw.startswith("第") and raw.endswith("章"):
            return raw
        return raw
    if seat.batches:
        if len(seat.batches) == 1:
            return f"第 {seat.batches[0]} 批"
        return f"第 {seat.batches[0]} 至 {seat.batches[-1]} 批"
    return ""


def _bubble_label(seat: StudioSeat) -> str:
    kind = seat.hint_kind
    if kind == HINT_NONE:
        return ""
    text = _text(seat.hint_text)
    count = seat.hint_count
    if kind == HINT_TERMS_LOCKED and count is not None:
        return f"✓ {count}"
    if kind in {HINT_BLOCKING, HINT_REVIEW_NEEDED, HINT_TERMS_CONFLICT,
                HINT_TERMS_PENDING} and count:
        return f"{count} {text or kind}"
    if kind == HINT_FAILED:
        return text or "失败"
    if kind == HINT_PENDING_APPROVAL:
        return text or "待审批"
    if kind == HINT_DELIVERY_READY:
        return text or "可交付"
    if kind == HINT_DELIVERY_BLOCKED:
        return text or "交付阻断"
    return text or kind


def _role_name(seat: StudioSeat) -> str:
    label = seat.role_label or ROLE_LABELS.get(seat.role, seat.role)
    if seat.index is not None and seat.role in {ROLE_TRANSLATOR, ROLE_REVIEWER}:
        return f"{label} {seat.index}"
    return label


def _state_phrase(seat: StudioSeat) -> str:
    if seat.state == STATE_IDLE:
        return "待机中"
    if seat.state == STATE_NEEDS_CHIEF:
        bubble = _bubble_label(seat)
        return f"需要总编拍板，{bubble}" if bubble else "需要总编拍板"
    if seat.state != STATE_WORKING:
        return _STATE_LABELS.get(seat.state, seat.state)
    verb = {
        ROLE_ARCHIVIST: "正在建档",
        ROLE_TERMINOLOGIST: "正在整理术语",
        ROLE_TRANSLATOR: "正在翻译",
        ROLE_REVIEWER: "正在审校",
        ROLE_DELIVERER: "正在交付",
        ROLE_CHIEF: "正在处理稿件",
    }.get(seat.role, "正在工作")
    range_phrase = _chapter_phrase(seat)
    if not range_phrase:
        return verb
    if range_phrase.startswith("第"):
        return f"{verb}{range_phrase}"
    return f"{verb} {range_phrase}"


def accessible_text(seat: StudioSeat) -> str:
    """Screen-reader text for one seat, e.g. 译员 3，正在翻译第 7 至 9 章，进度 82%。"""
    parts = [_role_name(seat), _state_phrase(seat)]
    if seat.progress is not None:
        parts.append(f"进度 {seat.progress}%")
    elif seat.state == STATE_WORKING:
        parts.append("进度 —")
    return "，".join(parts)


def accessible_description(seat: StudioSeat) -> str:
    lines = [
        accessible_text(seat),
        f"状态：{_STATE_LABELS.get(seat.state, seat.state)}",
    ]
    if seat.batches:
        lines.append("批次：" + "、".join(str(value) for value in seat.batches))
    if _chapter_phrase(seat):
        lines.append("范围：" + _chapter_phrase(seat))
    if seat.hint_kind != HINT_NONE:
        lines.append("提示：" + _bubble_label(seat))
    lines.append("模型连接：" + (_text(seat.model_label) or "—"))
    return "\n".join(lines)


class SeatHotspot(QAbstractButton):
    """Native, transparent button hit area equivalent to one painted seat."""

    def __init__(self, seat: StudioSeat, owner: "StudioView") -> None:
        super().__init__(owner)
        self._seat = seat
        self._owner = owner
        self._seat_id = seat.seat_id
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setCheckable(False)
        self.clicked.connect(self._clicked)
        self.set_seat(seat)

    @property
    def seat_id(self) -> str:
        return self._seat_id

    @property
    def seat(self) -> StudioSeat:
        return self._seat

    def set_seat(self, seat: StudioSeat) -> None:
        self._seat = seat
        self._seat_id = seat.seat_id
        name = accessible_text(seat)
        description = accessible_description(seat)
        self.setAccessibleName(name)
        self.setAccessibleDescription(description)
        self.setToolTip(description)
        self.setObjectName(f"studioSeat_{seat.zone}_{seat.role}")
        self.update()

    def _clicked(self) -> None:
        self._owner.select_seat(self._seat_id)

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().focusInEvent(event)
        self._owner._on_hotspot_focused(self._seat_id)
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        if not self.hasFocus():
            return
        tokens = _tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(theme.qcolor(tokens["accent"]), 2))
        painter.drawRoundedRect(rect, theme.RADIUS["md"], theme.RADIUS["md"])
        painter.end()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right,
                   Qt.Key.Key_Up, Qt.Key.Key_Down):
            self._owner._move_focus_from(self._seat_id, key)
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class InspectorDrawer(QWidget):
    """Right-side (or narrow bottom) drawer showing the selected seat facts."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._seat: Optional[StudioSeat] = None
        self._snapshot: Optional[StudioSnapshot] = None
        self.setObjectName("studioInspectorDrawer")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAccessibleName(i18n.tr("工位检视"))
        self.setAccessibleDescription(i18n.tr("点击任意席位查看详情"))

    @property
    def seat(self) -> Optional[StudioSeat]:
        return self._seat

    def set_context(self, seat: Optional[StudioSeat],
                    snapshot: Optional[StudioSnapshot]) -> None:
        self._seat = seat
        self._snapshot = snapshot
        if seat is None:
            self.setAccessibleName(i18n.tr("工位检视"))
            self.setAccessibleDescription(i18n.tr("点击任意席位查看详情"))
        else:
            self.setAccessibleName(
                i18n.tr("工位检视：{v0}", v0=accessible_text(seat)))
            self.setAccessibleDescription("\n".join(self.lines()))
        self.update()

    def lines(self) -> Tuple[str, ...]:
        if self._seat is None:
            return (i18n.tr("工位检视"), i18n.tr("点击任意席位查看详情"))
        seat = self._seat
        state = _STATE_LABELS.get(seat.state, seat.state)
        hint = _bubble_label(seat)
        range_text = _chapter_phrase(seat)
        if not range_text and seat.batches:
            range_text = "、".join(str(value) for value in seat.batches)
        progress = (f"{seat.progress}%" if seat.progress is not None else "—")
        return (
            i18n.tr("工位检视"),
            _role_name(seat),
            i18n.tr("状态：{v0}", v0=state + (f" · {hint}" if hint else "")),
            i18n.tr("范围：{v0}", v0=range_text or "—"),
            i18n.tr("进度：{v0}", v0=progress),
            i18n.tr("模型连接：{v0}", v0=_text(seat.model_label) or "—"),
            i18n.tr("最近产出：{v0}", v0="—"),
            i18n.tr("用量：{v0}", v0="—"),
            i18n.tr("隐私：{v0}", v0="—"),
        )

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        tokens = _tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        card = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QPen(theme.qcolor(tokens["border-subtle"]), 1))
        painter.setBrush(theme.qcolor(tokens["bg-surface"]))
        painter.drawRoundedRect(card, theme.RADIUS["md"], theme.RADIUS["md"])
        lines = self.lines()
        if not lines:
            painter.end()
            return
        padding = theme.SPACE["md"]
        x = card.left() + padding
        width = max(0.0, card.width() - 2 * padding)
        y = card.top() + padding
        title_font = _font(theme.FONT_SIZES["label"], bold=True)
        body_font = _font(theme.FONT_SIZES["caption"])
        title_height = QFontMetrics(title_font).height() + 4
        body_height = QFontMetrics(body_font).height() + 3
        _draw_text(painter, QRectF(x, y, width, title_height), lines[0],
                   font=title_font, color=tokens["text-primary"])
        y += title_height + 4
        max_lines = max(1, int((card.bottom() - padding - y) // body_height))
        for line in lines[1:1 + max_lines]:
            _draw_text(painter, QRectF(x, y, width, body_height), line,
                       font=body_font, color=tokens["text-secondary"])
            y += body_height
        painter.end()


class StudioView(QWidget):
    """Single-canvas studio stage driven exclusively by ``StudioSnapshot``."""

    seatSelected = Signal(str)
    seatActivated = Signal(str)
    snapshotChanged = Signal(object)

    def __init__(self, snapshot: Optional[StudioSnapshot] = None,
                 parent: Optional[QWidget] = None, *,
                 resources_dir: Path | str | None = None) -> None:
        if isinstance(snapshot, QWidget) and parent is None:
            parent, snapshot = snapshot, None
        super().__init__(parent)
        self._resources_dir = Path(resources_dir) if resources_dir is not None else None
        self._snapshot: Optional[StudioSnapshot] = None
        self._hotspots: Dict[str, SeatHotspot] = {}
        self._selected_seat_id = ""
        self._frame_index = 0
        self._zone_rects: Dict[str, QRectF] = {}
        self._seat_rects: Dict[str, QRectF] = {}
        self._stage_rect = QRectF()
        self._inspector_rect = QRectF()
        self._layout_mode = "stage"
        self._layout_size: Tuple[int, int] = (0, 0)
        self.setObjectName("studioView")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMinimumSize(640, 480)
        self.resize(1280, 780)
        self._timer = QTimer(self)
        self._timer.setInterval(TIMER_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self._inspector = InspectorDrawer(self)
        self._inspector.setObjectName("studioInspectorDrawer")
        self._inspector.hide()
        if snapshot is not None:
            self.set_snapshot(snapshot)
        else:
            self._relayout()

    # ---- public API ---------------------------------------------------------
    @property
    def snapshot(self) -> Optional[StudioSnapshot]:
        return self._snapshot

    @property
    def inspector(self) -> InspectorDrawer:
        return self._inspector

    @property
    def inspector_drawer(self) -> InspectorDrawer:
        return self._inspector

    @property
    def hotspots(self) -> Mapping[str, SeatHotspot]:
        return dict(self._hotspots)

    @property
    def seat_buttons(self) -> Mapping[str, SeatHotspot]:
        return self.hotspots

    @property
    def timer(self) -> QTimer:
        return self._timer

    @property
    def animation_timer(self) -> QTimer:
        return self._timer

    @property
    def selected_seat_id(self) -> str:
        return self._selected_seat_id

    @property
    def frame_index(self) -> int:
        return self._frame_index

    @property
    def is_narrow(self) -> bool:
        return self.width() <= NARROW_BREAKPOINT

    @property
    def layout_mode(self) -> str:
        self._ensure_layout()
        return self._layout_mode

    @property
    def has_working_seats(self) -> bool:
        return bool(self._snapshot and any(
            seat.state == STATE_WORKING for seat in self._snapshot.seats))

    def hotspot(self, seat_id: str) -> Optional[SeatHotspot]:
        self._ensure_layout()
        return self._hotspots.get(str(seat_id or ""))

    def seat_rect(self, seat_id: str) -> Optional[QRectF]:
        self._ensure_layout()
        rect = self._seat_rects.get(str(seat_id or ""))
        return QRectF(rect) if rect is not None else None

    def zone_rect(self, zone_key: str) -> Optional[QRectF]:
        self._ensure_layout()
        rect = self._zone_rects.get(str(zone_key or ""))
        return QRectF(rect) if rect is not None else None

    def focus_order(self) -> Tuple[str, ...]:
        return tuple(self._hotspots)

    def select_seat(self, seat_id: str) -> None:
        wanted = str(seat_id or "")
        if wanted and wanted not in self._hotspots:
            return
        changed = wanted != self._selected_seat_id
        self._selected_seat_id = wanted
        seat = self._hotspots[wanted].seat if wanted else None
        self._inspector.set_context(seat, self._snapshot)
        if changed:
            self.seatSelected.emit(wanted)
        self.seatActivated.emit(wanted)
        self.update()

    def set_snapshot(self, snapshot: Optional[StudioSnapshot | Mapping[str, Any]]) -> None:
        if isinstance(snapshot, Mapping):
            snapshot = build_studio_snapshot(snapshot)
        elif snapshot is not None and not isinstance(snapshot, StudioSnapshot):
            raise TypeError("StudioView.set_snapshot expects StudioSnapshot or mapping")
        self._snapshot = snapshot
        seats = list(snapshot.seats) if snapshot is not None else []
        wanted_ids = {seat.seat_id for seat in seats}
        for seat_id in list(self._hotspots):
            if seat_id not in wanted_ids:
                hotspot = self._hotspots.pop(seat_id)
                hotspot.hide()
                hotspot.deleteLater()
        for seat in seats:
            hotspot = self._hotspots.get(seat.seat_id)
            if hotspot is None:
                hotspot = SeatHotspot(seat, self)
                self._hotspots[seat.seat_id] = hotspot
                hotspot.show()
            else:
                hotspot.set_seat(seat)
                hotspot.show()
        ordered = [self._hotspots[seat.seat_id] for seat in seats
                   if seat.seat_id in self._hotspots]
        for first, second in zip(ordered, ordered[1:]):
            QWidget.setTabOrder(first, second)
        if self._selected_seat_id and self._selected_seat_id not in self._hotspots:
            self._selected_seat_id = ""
        selected = self._hotspots.get(self._selected_seat_id)
        self._inspector.set_context(
            selected.seat if selected is not None else None, snapshot)
        self._inspector.show()
        self._relayout()
        self._sync_timer()
        self.snapshotChanged.emit(snapshot)
        self.update()

    # ---- animation / visibility --------------------------------------------
    def _sync_timer(self) -> None:
        should_run = bool(
            self.isVisible()
            and not motion.reduced()
            and self.has_working_seats)
        if should_run:
            if not self._timer.isActive():
                self._timer.start()
        else:
            if self._timer.isActive():
                self._timer.stop()

    def _on_tick(self) -> None:
        if not self.isVisible() or motion.reduced() or not self.has_working_seats:
            self._sync_timer()
            return
        self._frame_index = (self._frame_index + 1) % SPRITE_FRAME_COUNT
        if self._snapshot is not None:
            for seat in self._snapshot.seats:
                if seat.state == STATE_WORKING:
                    rect = self._seat_rects.get(seat.seat_id)
                    if rect is not None:
                        self.update(rect.toAlignedRect().adjusted(-8, -8, 8, 8))
        else:
            self.update()

    def seat_frame(self, seat: StudioSeat) -> int:
        if motion.reduced():
            return PEAK_FRAME if seat.state == STATE_WORKING else 0
        if seat.state != STATE_WORKING:
            return 0
        phase = (sum(ord(ch) for ch in seat.seat_id) % SPRITE_FRAME_COUNT)
        return (self._frame_index + phase) % SPRITE_FRAME_COUNT

    def frame_for(self, seat: StudioSeat) -> int:
        return self.seat_frame(seat)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        self._relayout()
        self._sync_timer()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().hideEvent(event)
        self._timer.stop()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._relayout()

    def resize(self, *args) -> None:
        super().resize(*args)
        self._relayout()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            self.update()

    # ---- keyboard / focus ---------------------------------------------------
    def _move_focus_from(self, seat_id: str, key: Qt.Key) -> None:
        order = list(self._hotspots)
        if not order or seat_id not in order:
            return
        index = order.index(seat_id)
        delta = -1 if key in (Qt.Key.Key_Left, Qt.Key.Key_Up) else 1
        target = self._hotspots[order[(index + delta) % len(order)]]
        target.setFocus(Qt.FocusReason.TabFocusReason)

    def _on_hotspot_focused(self, seat_id: str) -> None:
        if seat_id != self._selected_seat_id:
            self.select_seat(seat_id)

    # ---- layout -------------------------------------------------------------
    def _ensure_layout(self) -> None:
        if self._layout_size != (self.width(), self.height()):
            self._relayout()

    def _relayout(self) -> None:
        if not hasattr(self, "_inspector"):
            return
        width = max(1, self.width())
        height = max(1, self.height())
        self._layout_size = (width, height)
        self._zone_rects = {}
        self._seat_rects = {}
        if width <= NARROW_BREAKPOINT:
            self._layout_mode = "card_flow"
            self._layout_card_flow(width, height)
        else:
            self._layout_mode = "stage"
            self._layout_stage(width, height)
        for seat_id, hotspot in self._hotspots.items():
            rect = self._seat_rects.get(seat_id)
            if rect is not None:
                hotspot.setGeometry(rect.toAlignedRect())
            else:
                hotspot.setGeometry(0, 0, 0, 0)
        self._inspector.setGeometry(self._inspector_rect.toAlignedRect())
        self.update()

    def _layout_stage(self, width: int, height: int) -> None:
        margin = theme.SPACE["md"]
        inspector_w = max(312, min(344, int(width * 0.27)))
        self._inspector_rect = QRectF(
            width - inspector_w - margin, margin, inspector_w,
            max(0, height - 2 * margin))
        self._stage_rect = QRectF(
            margin, margin, max(0, width - inspector_w - 3 * margin),
            max(0, height - 2 * margin))
        stage = self._stage_rect
        sw, sh = stage.width(), stage.height()
        gap = theme.SPACE["sm"]
        zone_rects = {
            ZONE_PLANNING: QRectF(
                stage.left(), stage.top(),
                max(0, sw * 0.28 - gap / 2), max(0, sh * 0.28)),
            ZONE_REVIEWERS: QRectF(
                stage.left() + sw * 0.66, stage.top(),
                max(0, sw * 0.34), max(0, sh * 0.28)),
            ZONE_TRANSLATORS: QRectF(
                stage.left(), stage.top() + sh * 0.31,
                max(0, sw * 0.60), max(0, sh * 0.34)),
            ZONE_DELIVERY: QRectF(
                stage.left() + sw * 0.66, stage.top() + sh * 0.34,
                max(0, sw * 0.34), max(0, sh * 0.25)),
            ZONE_CHIEF: QRectF(
                stage.left() + sw * 0.24, stage.top() + sh * 0.68,
                max(0, sw * 0.52), max(0, sh * 0.32)),
        }
        self._zone_rects = zone_rects
        self._place_zone_seats(zone_rects, title_height=22, padding=8)

    def _layout_card_flow(self, width: int, height: int) -> None:
        margin = theme.SPACE["sm"]
        gap = theme.SPACE["xs"]
        inspector_h = min(190, max(136, int(height * 0.24)))
        self._inspector_rect = QRectF(
            margin, max(0, height - inspector_h - margin),
            max(0, width - 2 * margin), inspector_h)
        stage_h = max(0, height - inspector_h - 3 * margin)
        self._stage_rect = QRectF(
            margin, margin, max(0, width - 2 * margin), stage_h)
        zone_rects: Dict[str, QRectF] = {}
        zones = self._snapshot.zones if self._snapshot is not None else ()
        zone_order = [zone.key for zone in zones] or list(ZONE_ORDER)
        count = max(1, len(zone_order))
        card_h = max(48.0, min(92.0, (stage_h - gap * (count - 1)) / count))
        y = self._stage_rect.top()
        for key in zone_order:
            zone_rects[key] = QRectF(
                self._stage_rect.left(), y, self._stage_rect.width(), card_h)
            y += card_h + gap
        self._zone_rects = zone_rects
        self._place_zone_seats(zone_rects, title_height=18, padding=6)

    def _place_zone_seats(self, zone_rects: Mapping[str, QRectF], *,
                          title_height: float, padding: float) -> None:
        zones = self._snapshot.zones if self._snapshot is not None else ()
        for zone in zones:
            zone_rect = zone_rects.get(zone.key)
            if zone_rect is None:
                continue
            seats = list(zone.seats)
            if not seats:
                continue
            inner = QRectF(
                zone_rect.left() + padding, zone_rect.top() + title_height,
                max(0, zone_rect.width() - 2 * padding),
                max(0, zone_rect.height() - title_height - padding))
            gap = theme.SPACE["xs"]
            seat_w = max(1.0, (inner.width() - gap * (len(seats) - 1))
                         / len(seats))
            for index, seat in enumerate(seats):
                self._seat_rects[seat.seat_id] = QRectF(
                    inner.left() + index * (seat_w + gap), inner.top(),
                    seat_w, inner.height())

    # ---- painting -----------------------------------------------------------
    def _tokens(self) -> Dict[str, str]:
        return _tokens()

    def _sprite_pixmap(self, role: str) -> Optional[QPixmap]:
        return load_sprite_sheet(role, self._resources_dir)

    def sprite_pixmap(self, role: str) -> Optional[QPixmap]:
        return self._sprite_pixmap(role)

    def _paint_background(self, painter: QPainter, tokens: Dict[str, str]) -> None:
        painter.fillRect(self.rect(), theme.qcolor(tokens["bg-page"]))
        stage = self._stage_rect
        if stage.width() > 0 and stage.height() > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qcolor(tokens["bg-surface-subtle"]))
            painter.drawRoundedRect(stage, theme.RADIUS["md"], theme.RADIUS["md"])

    def _paint_zone(self, painter: QPainter, zone: StudioZone,
                    tokens: Dict[str, str]) -> None:
        rect = self._zone_rects.get(zone.key)
        if rect is None or rect.width() <= 0 or rect.height() <= 0:
            return
        painter.setPen(QPen(theme.qcolor(tokens["border-subtle"]), 1))
        painter.setBrush(theme.qcolor(tokens["bg-surface"]))
        painter.drawRoundedRect(rect, theme.RADIUS["md"], theme.RADIUS["md"])
        title_font = _font(theme.FONT_SIZES["label"], bold=True)
        title = i18n.tr(zone.title or ZONE_TITLES.get(zone.key, zone.key))
        _draw_text(
            painter,
            QRectF(rect.left() + theme.SPACE["sm"], rect.top() + 4,
                   max(0, rect.width() - 2 * theme.SPACE["sm"] - 52), 18),
            title, font=title_font, color=tokens["text-secondary"])
        if zone.overflow and zone.overflow_badge:
            badge_w = 58.0
            badge = QRectF(rect.right() - badge_w - 6, rect.top() + 5,
                           badge_w, 18)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qcolor(tokens["warning-soft"]))
            painter.drawRoundedRect(badge, 9, 9)
            _draw_text(painter, badge, zone.overflow_badge,
                       font=_font(theme.FONT_SIZES["micro"], bold=True),
                       color=tokens["warning"],
                       align=int(Qt.AlignmentFlag.AlignCenter))
        if zone.notice and not zone.seats:
            _draw_text(
                painter,
                rect.adjusted(theme.SPACE["sm"], 26, -theme.SPACE["sm"], -4),
                zone.notice,
                font=_font(theme.FONT_SIZES["caption"]),
                color=tokens["text-muted"],
                align=int(Qt.AlignmentFlag.AlignCenter))
        for seat in zone.seats:
            self._paint_seat(painter, seat, tokens)

    def _paint_seat(self, painter: QPainter, seat: StudioSeat,
                    tokens: Dict[str, str]) -> None:
        rect = self._seat_rects.get(seat.seat_id)
        if rect is None or rect.width() <= 0 or rect.height() <= 0:
            return
        selected = seat.seat_id == self._selected_seat_id
        if selected:
            painter.setPen(QPen(theme.qcolor(tokens["accent"]), 1.5))
            painter.setBrush(theme.qcolor(tokens["accent-soft"]))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1),
                                    theme.RADIUS["sm"], theme.RADIUS["sm"])
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qcolor(tokens["bg-surface-subtle"]))
            painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2),
                                    theme.RADIUS["sm"], theme.RADIUS["sm"])
        frame = self.seat_frame(seat)
        inner = rect.adjusted(5, 5, -5, -5)
        sprite_side = max(20.0, min(inner.width() * 0.52,
                                    inner.height() * 0.52, 72.0))
        sprite_rect = QRectF(
            inner.center().x() - sprite_side / 2, inner.top(),
            sprite_side, sprite_side)
        self._paint_sprite(painter, seat, sprite_rect, frame, tokens)
        label_top = sprite_rect.bottom() + 3
        label_h = min(16.0, max(0.0, inner.bottom() - label_top))
        if label_h >= 8:
            _draw_text(
                painter,
                QRectF(inner.left(), label_top, inner.width(), label_h),
                _role_name(seat),
                font=_font(theme.FONT_SIZES["micro"], bold=True),
                color=tokens["text-primary"],
                align=int(Qt.AlignmentFlag.AlignCenter))
        capsule = _chapter_phrase(seat)
        if capsule and inner.height() > 64:
            capsule_rect = QRectF(
                inner.left(), inner.bottom() - 14, inner.width(), 14)
            _draw_text(
                painter, capsule_rect,
                (f"{_role_name(seat)} · {capsule}"
                 if seat.role in {ROLE_TRANSLATOR, ROLE_REVIEWER}
                 else capsule),
                font=_font(theme.FONT_SIZES["micro"]),
                color=tokens["text-muted"],
                align=int(Qt.AlignmentFlag.AlignCenter))
        if seat.progress is not None and inner.height() > 48:
            bar_w = max(12.0, inner.width() - 8)
            bar_rect = QRectF(inner.left() + 4, inner.bottom() - 4,
                              bar_w, 3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qcolor(tokens["border-subtle"]))
            painter.drawRoundedRect(bar_rect, 1.5, 1.5)
            fill = QRectF(bar_rect.left(), bar_rect.top(),
                          bar_rect.width() * max(0, min(100, seat.progress)) / 100,
                          bar_rect.height())
            painter.setBrush(theme.qcolor(tokens["accent"]))
            painter.drawRoundedRect(fill, 1.5, 1.5)
        bubble = _bubble_label(seat)
        if bubble and seat.hint_kind != HINT_NONE:
            soft_token, ink_token = _TONE_TOKENS.get(seat.tone, _TONE_TOKENS["neutral"])
            bubble_font = _font(theme.FONT_SIZES["micro"], bold=True)
            metrics = QFontMetrics(bubble_font)
            bubble_w = min(inner.width(), max(34.0, metrics.horizontalAdvance(bubble) + 12.0))
            bubble_h = 16.0
            bubble_rect = QRectF(
                inner.center().x() - bubble_w / 2, rect.top() + 3,
                bubble_w, bubble_h)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qcolor(tokens[soft_token]))
            painter.drawRoundedRect(bubble_rect, bubble_h / 2, bubble_h / 2)
            _draw_text(painter, bubble_rect, bubble, font=bubble_font,
                       color=tokens[ink_token],
                       align=int(Qt.AlignmentFlag.AlignCenter))

    def _paint_sprite(self, painter: QPainter, seat: StudioSeat,
                      rect: QRectF, frame: int,
                      tokens: Dict[str, str]) -> None:
        if rect.width() <= 0 or rect.height() <= 0:
            return
        pixmap = self._sprite_pixmap(seat.role)
        if pixmap is not None and not pixmap.isNull():
            frame_w = max(1, pixmap.width() // SPRITE_FRAME_COUNT)
            source = QRect((frame % SPRITE_FRAME_COUNT) * frame_w, 0,
                           frame_w, pixmap.height())
            painter.drawPixmap(rect.toRect(), pixmap, source)
            return
        soft_token, ink_token = _ROLE_TONE.get(
            seat.role, ("bg-surface-sunken", "text-primary"))
        offset = 0.0
        if seat.state == STATE_WORKING:
            offset = (0.0, -2.0, 0.0, 2.0)[frame % SPRITE_FRAME_COUNT]
        body = rect.adjusted(2, 2 + offset, -2, -2 + offset)
        painter.setPen(QPen(theme.qcolor(tokens[ink_token]), 1.2))
        painter.setBrush(theme.qcolor(tokens[soft_token]))
        painter.drawRoundedRect(body, theme.RADIUS["sm"], theme.RADIUS["sm"])
        glyph = _ROLE_GLYPH.get(seat.role, _role_name(seat)[:1])
        if seat.index is not None and seat.role in {ROLE_TRANSLATOR, ROLE_REVIEWER}:
            glyph = f"{glyph}{seat.index}"
        _draw_text(painter, body, glyph,
                   font=_font(max(10, int(min(body.width(), body.height()) * 0.38)),
                              bold=True),
                   color=tokens[ink_token],
                   align=int(Qt.AlignmentFlag.AlignCenter))
        if seat.state == STATE_WORKING:
            dot = QRectF(body.right() - 9, body.top() + 5, 5, 5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qcolor(tokens["accent"]))
            painter.drawEllipse(dot)
        elif seat.state == STATE_NEEDS_CHIEF:
            soft, ink = _TONE_TOKENS.get(seat.tone, _TONE_TOKENS["warning"])
            dot = QRectF(body.right() - 9, body.top() + 5, 6, 6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qcolor(tokens[ink]))
            painter.drawEllipse(dot)

    def _paint_delivery_path(self, painter: QPainter,
                             tokens: Dict[str, str]) -> None:
        if self._snapshot is None or not self._snapshot.delivery_ready:
            return
        delivery = self._seat_rects.get("delivery:deliverer:1")
        chief = self._seat_rects.get("chief:chief_editor")
        if delivery is None or chief is None:
            return
        start = delivery.center()
        end = chief.center()
        pen = QPen(theme.qcolor(tokens["accent"]), 2, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(start, end)
        arrow = QPainterPath()
        arrow.moveTo(end)
        arrow.lineTo(end.x() - 8, end.y() - 4)
        arrow.lineTo(end.x() - 8, end.y() + 4)
        arrow.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.qcolor(tokens["accent"]))
        painter.drawPath(arrow)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        self._ensure_layout()
        tokens = self._tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._paint_background(painter, tokens)
        snapshot = self._snapshot
        if snapshot is None:
            _draw_text(
                painter, QRectF(self.rect()),
                i18n.tr("暂无译社状态"),
                font=_font(theme.FONT_SIZES["body"]),
                color=tokens["text-muted"],
                align=int(Qt.AlignmentFlag.AlignCenter))
            painter.end()
            return
        self._paint_delivery_path(painter, tokens)
        zones_by_key = {zone.key: zone for zone in snapshot.zones}
        for key in ZONE_ORDER:
            zone = zones_by_key.get(key)
            if zone is not None:
                self._paint_zone(painter, zone, tokens)
        painter.end()
